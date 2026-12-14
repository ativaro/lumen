// Render Plasma's installed style assets in isolation and respect the session's KConfig policy.
#include "configsync.h"
#include "plasmastylepackage.h"
#include <QStandardPaths>
#include <KConfig>
#include <KConfigGroup>
#include <KDesktopFile>
#include <KPluginMetaData>
#include <QCollator>
#include <KSvg/FrameSvg>
#include <KSvg/ImageSet>
#include <QSet>
#include <QApplication>
#include <QBuffer>
#include <QFile>
#include <QLocale>
#include <QPainter>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <algorithm>
#include <memory>

static QJsonObject state(const KConfig &config)
{
    const auto group = config.group("Theme");
    return {{"theme", group.readEntry("name", QStringLiteral("default"))},
            {"locked", config.isImmutable() || group.isImmutable() || group.isEntryImmutable("name")}};
}

enum class Sample { Panel, Calendar, Button };

static QJsonValue sample(KSvg::ImageSet &theme, Sample kind)
{
    const bool button = kind == Sample::Button;
    const bool calendar = kind == Sample::Calendar;
    const QString path = button ? QStringLiteral("widgets/button") : calendar ? QStringLiteral("dialogs/background")
                                                                               : QStringLiteral("widgets/panel-background");
    const QSize size = button ? QSize(156, 68) : calendar ? QSize(132, 112) : QSize(210, 66);
    KSvg::FrameSvg frame;
    frame.setUsingRenderingCache(false);
    frame.setCacheAllRenderedFrames(false);
    frame.setImageSet(&theme);
    frame.setImagePath(path);
    if (button)
        frame.setElementPrefix(QStringLiteral("normal"));
    if (!frame.hasElement(button ? QStringLiteral("normal-center") : QStringLiteral("center")))
        return QJsonValue::Null;
    frame.resizeFrame(size);
    auto image = frame.framePixmap();
    if (image.isNull())
        return QJsonValue::Null;
    {
        QPainter painter(&image);
        painter.setPen(frame.color(button ? KSvg::Svg::ButtonText : KSvg::Svg::Text));
        auto font = QGuiApplication::font();
        font.setPixelSize(calendar ? 24 : 30);
        painter.setFont(font);
        if (calendar) {
            painter.drawText(image.rect().adjusted(0, 6, 0, -54), Qt::AlignCenter,
                             QLocale().standaloneMonthName(6, QLocale::ShortFormat));
            font.setPixelSize(44);
            painter.setFont(font);
            painter.drawText(image.rect().adjusted(0, 37, 0, -5), Qt::AlignCenter, QStringLiteral("18"));
        } else {
            painter.drawText(image.rect(), Qt::AlignCenter, button ? QStringLiteral("OK") : QStringLiteral("09:41"));
        }
    }
    QBuffer bytes;
    bytes.open(QIODevice::WriteOnly);
    if (!image.save(&bytes, "PNG"))
        return QJsonValue::Null;
    return QString::fromLatin1(bytes.data().toBase64());
}

// Desktop style IDs are directory names. Several shipped Breeze variants share
// the same KPlugin.Id, and personal packages precede system packages.
static QString displayName(const QString &directory, const QString &id)
{
    const QString json = directory + "/metadata.json";
    if (QFileInfo(json).isFile()) {
        const auto name = KPluginMetaData::fromJsonFile(json).name();
        return name.isEmpty() ? id : name;
    }
    const auto legacy = directory + "/metadata.desktop";
    if (!QFileInfo(legacy).isFile())
        return {};
    const KDesktopFile file(legacy);
    if (file.noDisplay())
        return {};
    const auto name = file.readName();
    return name.isEmpty() ? id : name;
}

static QJsonObject catalogue(const QStringList &roots, const KConfig &config)
{
    QList<QJsonObject> styles;
    QSet<QString> known;
    for (const auto &root : roots) {
        const QDir directory(root);
        const auto entries = directory.entryList(QDir::Dirs | QDir::Hidden | QDir::NoDotAndDotDot);
        for (const auto &id : entries) {
            if (known.contains(id))
                continue;
            const auto path = directory.filePath(id);
            const auto title = displayName(path, id);
            if (title.isEmpty())
                continue;
            known.insert(id);
            const KConfig properties(path + "/plasmarc", KConfig::SimpleConfig);
            const KConfig legacy(path + "/metadata.desktop", KConfig::SimpleConfig);
            const auto fallback = properties.group("Settings").readEntry("FallbackTheme", legacy.group("Settings").readEntry("FallbackTheme", QString()));
            styles.append({{"id", id}, {"name", title}, {"directory", path}, {"fallback", fallback}});
        }
    }
    QCollator order;
    order.setCaseSensitivity(Qt::CaseInsensitive);
    std::stable_sort(styles.begin(), styles.end(), [&order](const QJsonObject &a, const QJsonObject &b) {
        return order.compare(a["name"].toString(), b["name"].toString()) < 0;
    });
    QJsonArray rows;
    for (const auto &row : styles)
        rows.append(row);
    return {{"themes", rows}, {"state", state(config)}, {"userRoot",
            QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation) + "/plasma/desktoptheme"}};
}

static QJsonObject applyStyle(KConfig &config, const QString &id, const QString &expected)
{
    config.reparseConfiguration();
    const auto before = state(config);
    if (before["locked"].toBool())
        return {{"error", "locked"}};
    if (before != QJsonDocument::fromJson(expected.toUtf8()).object())
        return {{"error", "changed"}};
    auto group = config.group("Theme");
    if (before["theme"].toString() != id) {
        if (id == "default" && !group.hasDefault("name"))
            group.revertToDefault("name", KConfig::Notify);
        else
            group.writeEntry("name", id, KConfig::Notify);
        if (!syncConfigNow(config))
            return {{"error", "write"}};
        config.reparseConfiguration();
    }
    const auto after = state(config);
    if (after["theme"].toString() != id)
        return {{"error", "write"}};
    return {{"state", after}};
}

static QJsonObject query(const QStringList &args)
{
    if (args.size() == 3 && args[0] == "--unpack")
        return unpackStyle(args[1], args[2]);

    KConfig config(QStringLiteral("plasmarc"));
    if (args == QStringList{"--state"})
        return {{"state", state(config)}};
    const QString base = QStringLiteral("plasma/desktoptheme");
    const auto roots = QStandardPaths::locateAll(QStandardPaths::GenericDataLocation, base, QStandardPaths::LocateDirectory);
    if (args == QStringList{"--list"})
        return catalogue(roots, config);
    const bool preview = args.size() == 2 && args[0] == "--preview";
    const bool generated = args.size() == 3 && args[0] == "--apply-generated";
    if (!preview && !generated && !(args.size() == 3 && args[0] == "--apply"))
        return {{"error", "invalid"}};
    const auto id = args[1];
    if (id.isEmpty() || id == "." || id == ".." || id.contains('/'))
        return {{"error", "missing"}};
    for (const auto &root : roots) {
        const auto directory = QDir(root).filePath(id);
        if (displayName(directory, id).isEmpty())
            continue;
        if (generated) {
            const auto personal = QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation) + "/" + base;
            const auto metadata = KPluginMetaData::fromJsonFile(directory + "/metadata.json");
            if (root != personal || !id.startsWith("org.lumen.") || metadata.rawData()["X-Lumen-Generated"].toInt() != 1)
                return {{"error", "missing"}};
        }
        if (!preview)
            return applyStyle(config, id, args[2]);
        KSvg::ImageSet theme(id, base);
        return {{"images", QJsonArray{sample(theme, Sample::Panel), sample(theme, Sample::Calendar),
                                      sample(theme, Sample::Button)}}};
    }
    return {{"error", "missing"}};
}

int main(int argc, char **argv)
{
    QStringList args;
    for (int i = 1; i < argc; ++i)
        args.append(QString::fromLocal8Bit(argv[i]));
    int appArgc = 1;
    const QString language = qEnvironmentVariable("LUMEN_LANGUAGE");
    if (language == "de" || language == "en") {
        qputenv("LANGUAGE", language.toLatin1());
        QLocale::setDefault(QLocale(language));
    }
    // Only rendering needs a display plugin. Listing, importing and applying
    // also run during setup, before any application window is open.
    std::unique_ptr<QCoreApplication> app;
    if (args.value(0) == "--preview")
        app = std::make_unique<QApplication>(appArgc, argv);
    else
        app = std::make_unique<QCoreApplication>(appArgc, argv);
    const auto output = QJsonDocument(query(args)).toJson(QJsonDocument::Compact);
    QFile stream;
    return stream.open(stdout, QIODevice::WriteOnly) && stream.write(output) == output.size() ? 0 : 1;
}
