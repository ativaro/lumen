// Read the session's selectable widget styles and render their real Qt controls in a preview process.
#include "configsync.h"
#include "fontpreferences.h"
#include "gtkstyle.h"
#include "windowframes.h"
#include "windowrules.h"
#include "windowplacements.h"
#include "toolbarpreferences.h"
#include "keyboardpreferences.h"
#include "keyboardlayouts.h"
#include <KConfig>
#include <KConfigGroup>
#include <KColorScheme>
#include <KSharedConfig>
#ifdef LUMEN_HAVE_UNION
#include <Union/PackageHandler.h>
#include <Union/StyleRegistry.h>
#endif
#include <QDir>
#include <QMap>
#include <QSet>
#include <QStandardPaths>
#include <QApplication>
#include <QBuffer>
#include <QCheckBox>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QFile>
#include <QDialog>
#include <QDialogButtonBox>
#include <QLabel>
#include <QLibrary>
#include <QLibraryInfo>
#include <QVBoxLayout>
#include <QRegularExpression>
#include <QImage>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLocale>
#include <QPainter>
#include <QPushButton>
#include <QSlider>
#include <QStyle>
#include <QStyleFactory>
#include <memory>

static QJsonObject failure(const char *reason)
{
    return {{"error", QLatin1String(reason)}};
}

static QJsonObject state(const KConfig &config)
{
    const auto group = config.group("KDE");
    const QString widget = group.readEntry("widgetStyle", QStringLiteral("Breeze"));
    const QString variant = group.readEntry("unionStyle", QStringLiteral("breeze"));
    const bool isUnion = widget.compare("Union", Qt::CaseInsensitive) == 0;
    const bool groupLocked = config.isImmutable() || group.isImmutable();
    return {{"theme", isUnion ? "union:" + variant : "qt:" + widget.toCaseFolded()},
            {"widget", widget}, {"variant", variant}, {"locked", groupLocked},
            {"widgetLocked", group.isEntryImmutable("widgetStyle")}, {"variantLocked", group.isEntryImmutable("unionStyle")}};
}

static bool restricted(const QJsonObject &before, const QString &engine, const QString &variant)
{
    return before["locked"].toBool()
        || (before["widgetLocked"].toBool() && before["widget"].toString().compare(engine, Qt::CaseInsensitive) != 0)
        || (before["variantLocked"].toBool() && !variant.isEmpty() && before["variant"].toString() != variant);
}

static QJsonValue image(QWidget &widget, const QSize &size)
{
    widget.resize(size.expandedTo(widget.minimumSizeHint()).boundedTo(QSize(320, 120)));
    widget.ensurePolished();
    QImage bitmap(widget.size() * 2, QImage::Format_ARGB32_Premultiplied);
    bitmap.setDevicePixelRatio(2);
    bitmap.fill(widget.palette().window().color());
    widget.render(&bitmap);
    QBuffer buffer;
    buffer.open(QIODevice::WriteOnly);
    if (!bitmap.save(&buffer, "PNG"))
        return QJsonValue::Null;
    return QString::fromLatin1(buffer.data().toBase64());
}

static QJsonObject samples()
{
    QPushButton button(QStringLiteral("OK"));
    QCheckBox check(QLocale().language() == QLocale::German ? QStringLiteral("Ein") : QStringLiteral("On"));
    check.setChecked(true);
    QSlider slider(Qt::Horizontal);
    slider.setRange(0, 100);
    slider.setValue(65);
    return {{"images", QJsonArray{image(button, {88, 32}), image(check, {72, 32}), image(slider, {112, 32})}}};
}

struct Style {
    QString name;
    QString engine;
    QString variant;
    QString configLibrary;
    QString id() const { return variant.isEmpty() ? "qt:" + engine.toCaseFolded() : "union:" + variant; }
};

static QList<Style> installedStyles()
{
    QMap<QString, QString> names;
    const auto keys = QStyleFactory::keys();
    for (const auto &key : keys)
        names.insert(key, key);
    const auto folders = QStandardPaths::locateAll(QStandardPaths::GenericDataLocation, QStringLiteral("kstyle/themes"),
                                                    QStandardPaths::LocateDirectory);
    QSet<QString> seen;
    QMap<QString, QString> configs;
    for (const QDir folder : folders) {
        const auto files = folder.entryList({QStringLiteral("*.themerc")}, QDir::Files);
        for (const auto &file : files) {
            if (seen.contains(file))
                continue;
            seen.insert(file);
            const KConfig metadata(folder.filePath(file), KConfig::SimpleConfig);
            const QString key = metadata.group("KDE").readEntry("WidgetStyle", QString());
            if (!names.contains(key) || !metadata.hasGroup("Misc"))
                continue;
            if (metadata.group("Desktop Entry").readEntry("Hidden", false))
                names.remove(key);
            else {
                const auto misc = metadata.group("Misc");
                names[key] = misc.readEntry("Name", key);
                const auto page = misc.readEntry("ConfigPage", QString());
                // Only load native plugins from Qt's installed style-config directory.
                static const QRegularExpression pattern(QStringLiteral("^kstyle_config/[A-Za-z0-9_-]+$"));
                if (pattern.match(page).hasMatch()) {
                    const auto root = QDir(QLibraryInfo::path(QLibraryInfo::PluginsPath));
                    const auto path = QFileInfo(root.filePath(page + ".so")).canonicalFilePath();
                    if (!path.isEmpty() && QFileInfo(path).absolutePath() == QDir(root.filePath("kstyle_config")).canonicalPath())
                        configs.insert(key, path);
                }
            }
        }
    }
    QList<Style> styles;
    for (auto it = names.cbegin(); it != names.cend(); ++it)
        styles.append({it.value(), it.key(), {}, configs.value(it.key())});
#ifdef LUMEN_HAVE_UNION
    if (keys.contains(QStringLiteral("Union"), Qt::CaseInsensitive)) {
        const auto packages = Union::StyleRegistry::instance()->packageHandler()->allPackages();
        for (const auto &package : packages) {
            if (package.isValid() && !package.isHidden())
                styles.append({package.name(), QStringLiteral("Union"), package.id(), {}});
        }
    }
#endif
    return styles;
}

static QJsonObject styleOptions(const Style &style)
{
    if (style.configLibrary.isEmpty()) return failure("missing");
    QLibrary library(style.configLibrary);
    using Create = QWidget *(*)(QWidget *);
    const auto create = reinterpret_cast<Create>(library.resolve("allocate_kstyle_config"));
    if (!create) return failure("missing");
    QDialog dialog;
    dialog.setWindowTitle(style.name);
    auto *body = create(&dialog);
    if (!body || body->metaObject()->indexOfMethod("save()") < 0) return failure("unavailable");
    auto *layout = new QVBoxLayout(&dialog);
    layout->addWidget(body);
    auto *actions = new QDialogButtonBox(QDialogButtonBox::Save | QDialogButtonBox::Cancel | QDialogButtonBox::RestoreDefaults, &dialog);
    layout->addWidget(actions);
    auto *save = actions->button(QDialogButtonBox::Save);
    if (QObject::connect(body, SIGNAL(changed(bool)), save, SLOT(setEnabled(bool)))) save->setEnabled(false);
    auto *defaults = actions->button(QDialogButtonBox::RestoreDefaults);
    defaults->setVisible(body->metaObject()->indexOfMethod("defaults()") >= 0);
    QObject::connect(defaults, &QPushButton::clicked, body, [body] { QMetaObject::invokeMethod(body, "defaults"); });
    QObject::connect(actions, &QDialogButtonBox::accepted, &dialog, &QDialog::accept);
    QObject::connect(actions, &QDialogButtonBox::rejected, &dialog, &QDialog::reject);
    if (dialog.exec() == QDialog::Accepted) {
        if (!QMetaObject::invokeMethod(body, "save")) return failure("write");
        auto signal = QDBusMessage::createSignal("/KGlobalSettings", "org.kde.KGlobalSettings", "notifyChange");
        signal << 2 << 0;
        QDBusConnection::sessionBus().send(signal);
    }
    return {{"closed", true}};
}

static QJsonObject query(const QStringList &args)
{
    KConfig config(QStringLiteral("kdeglobals"));
    auto current = state(config);
    if (args == QStringList{"--state"})
        return {{"state", current}};

    QJsonArray rows;
    const auto styles = installedStyles();
    for (const auto &choice : styles) {
        const auto &engine = choice.engine;
        const auto &variant = choice.variant;
        const auto id = choice.id();
        if (args == QStringList{"--list"}) {
            rows.append(QJsonObject{{"id", id}, {"name", choice.name}, {"options", !choice.configLibrary.isEmpty()}, {"locked", restricted(current, engine, variant)}});
            continue;
        }
        if (args.value(1) != id)
            continue;
        if (args[0] == "--style-options" && args.size() == 2) return styleOptions(choice);
        std::unique_ptr<QStyle> style(QStyleFactory::create(engine));
        if (!style)
            return failure("missing");
        if (args[0] == "--preview") {
            QApplication::setStyle(style.release());
            QApplication::setPalette(KColorScheme::createApplicationPalette(KSharedConfig::openConfig(QStringLiteral("kdeglobals"))));
            return samples();
        }
        if (args[0] != "--apply" || args.size() != 3)
            return failure("invalid");
        config.reparseConfiguration();
        current = state(config);
        if (restricted(current, engine, variant))
            return failure("locked");
        if (QJsonDocument::fromJson(args[2].toUtf8()).object() != current)
            return failure("changed");
        auto group = config.group("KDE");
        if (engine.compare(current["widget"].toString(), Qt::CaseInsensitive) != 0)
            group.writeEntry("widgetStyle", engine, KConfig::Notify);
        if (!variant.isEmpty() && variant != current["variant"].toString())
            group.writeEntry("unionStyle", variant, KConfig::Notify);
        if (!syncConfigNow(config))
            return failure("write");
        config.reparseConfiguration();
        const auto confirmed = state(config);
        if (confirmed["theme"] != id)
            return failure("write");
        auto changed = QDBusMessage::createSignal("/KGlobalSettings", "org.kde.KGlobalSettings", "notifyChange");
        changed << 2 << 0; // KDE GlobalChangeType::StyleChanged.
        return {{"state", confirmed}, {"notified", QDBusConnection::sessionBus().send(changed)}};
    }
    if (args == QStringList{"--list"})
        return {{"themes", rows}, {"state", current}};
    return failure("missing");
}

int main(int argc, char **argv)
{
    QStringList args;
    for (int i = 1; i < argc; ++i)
        args.append(QString::fromLocal8Bit(argv[i]));
    const auto language = qEnvironmentVariable("LUMEN_LANGUAGE");
    if (language == "de" || language == "en") {
        qputenv("LANGUAGE", language.toLatin1());
        QLocale::setDefault(QLocale(language));
    }
    // Union reads this override once per process; it never changes the live session during preview.
    if (args.value(0) == "--preview" && args.value(1).startsWith("union:"))
        qputenv("UNION_STYLE_NAME", args[1].mid(6).toUtf8());
    int appArgc = 1;
    QJsonObject reply;
    if (args.value(0) == "--unpack") {
        QCoreApplication app(appArgc, argv);
        reply = unpackGtkStyle(args);
    } else if (args.value(0).startsWith("--gtk-")) {
        reply = gtkStyle(args);
    } else if (args.value(0) == "--placements" || args.value(0) == "--write-placements") {
        QCoreApplication app(appArgc, argv);
        reply = windowPlacements(args);
    } else if (args.value(0) == "--rulebook" || args.value(0) == "--write-rulebook") {
        QCoreApplication app(appArgc, argv);
        reply = windowRules(args);
    } else if (args.value(0) == "--layout-state" || args.value(0) == "--layout-catalog" || args.value(0) == "--write-layouts") {
        QCoreApplication app(appArgc, argv);
        reply = keyboardLayouts(args);
    } else if (args.value(0) == "--keyboard" || args.value(0) == "--set-keyboard") {
        QCoreApplication app(appArgc, argv);
        reply = keyboardPreferences(args);
    } else if (args.value(0) == "--toolbars" || args.value(0) == "--set-toolbars") {
        QCoreApplication app(appArgc, argv);
        reply = toolbarPreferences(args);
    } else {
        QApplication app(appArgc, argv);
        if (args.value(0) == "--frames" || args.value(0) == "--set-frames")
            reply = windowFrames(args);
        else if (args.value(0) == "--smoothing" || args.value(0) == "--set-smoothing")
            reply = fontRendering(args);
        else
            reply = args.value(0) == "--fonts" || args.value(0) == "--set-fonts" ? fontPreferences(args) : query(args);
    }
    const auto bytes = QJsonDocument(reply).toJson(QJsonDocument::Compact);
    QFile output;
    return output.open(stdout, QIODevice::WriteOnly) && output.write(bytes) == bytes.size() ? 0 : 1;
}
