// Use the session's font settings data provider without opening its configuration window.
#include "fontpreferences.h"
#include <KCModuleData>
#include <KConfigGroup>
#include <KCoreConfigSkeleton>
#include <KPluginFactory>
#include <KPluginMetaData>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QJsonArray>
#include <QJsonDocument>
#include <QDir>
#include <QFile>
#include <QStandardPaths>
#include <QXmlStreamReader>
#include <fontconfig/fontconfig.h>
#include <memory>

namespace {
// The platform writer otherwise falls back to the first user rule in conf.d.
QString platformTarget(const QString &fallback)
{
    std::unique_ptr<FcStrList, decltype(&FcStrListDone)> files(FcConfigGetConfigFiles(nullptr), FcStrListDone);
    if (!files)
        return {};
    QString first;
    while (auto *file = FcStrListNext(files.get())) {
        const QString path = QFile::decodeName(reinterpret_cast<const char *>(file));
        if (!path.startsWith(QDir::homePath() + QLatin1Char('/')) || !QFileInfo(path).isFile())
            continue;
        if (path.endsWith("/fonts.conf") || path.endsWith("/.fonts.conf"))
            return path;
        if (first.isEmpty())
            first = path;
    }
    return first.isEmpty() ? fallback : first;
}

bool writableProfile()
{
    const QString normal = QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation) + "/fontconfig/fonts.conf";
    const QString legacy = QDir::home().filePath(".fonts.conf");
    const auto target = platformTarget(normal);
    if (target.isEmpty())
        return false;
    if (target != normal && target != legacy) {
        // Give the service its conventional destination, leaving custom snippets byte-for-byte intact.
        if (QFileInfo::exists(normal) || !QDir().mkpath(QFileInfo(normal).absolutePath()))
            return false;
        QFile stub(normal);
        const QByteArray emptyConfig("<fontconfig/>\n");
        if (!stub.open(QIODevice::WriteOnly | QIODevice::NewOnly))
            return false;
        const bool written = stub.write(emptyConfig) == emptyConfig.size() && stub.flush();
        stub.close();
        if (!written || !FcInitReinitialize() || platformTarget(normal) != normal) {
            if (stub.open(QIODevice::ReadOnly) && stub.readAll() == emptyConfig)
                stub.remove();
            return false;
        }
    }
    QFile file(target == legacy ? legacy : normal);
    const QFileInfo info(file);
    if (info.isSymLink() || !info.dir().isReadable() || !QFileInfo(info.absolutePath()).isWritable())
        return false;
    if (!info.exists())
        return true;
    if (!info.isFile() || !info.isWritable() || !file.open(QIODevice::ReadOnly))
        return false;
    QXmlStreamReader xml(&file);
    if (!xml.readNextStartElement() || xml.name() != u"fontconfig")
        return false;
    while (!xml.atEnd())
        xml.readNext();
    return !xml.hasError();
}

struct Field {
    const char *name;
    int maximum; // -1 denotes a boolean. Fontconfig enums reserve zero for "unset".
    bool indexed = false;
};
constexpr Field fields[] = {{"antiAliasing", -1}, {"hinting", 3, true}, {"subPixel", 4, true},
                            {"exclude", -1}, {"excludeFrom", 9999}, {"excludeTo", 9999}};
}

QJsonObject fontRendering(const QStringList &args)
{
    const auto meta = KPluginMetaData::findPluginById("plasma/kcms/systemsettings", "kcm_fonts");
    const std::unique_ptr<KCModuleData> data(KPluginFactory::instantiatePlugin<KCModuleData>(meta).plugin);
    if (!data)
        return {{"error", "unavailable"}};
    KCoreConfigSkeleton *settings = nullptr;
    for (auto *child : data->findChildren<KCoreConfigSkeleton *>()) {
        if (child->findItem("antiAliasing") && child->property("isAaImmutable").isValid()) {
            settings = child;
            break;
        }
    }
    if (!settings)
        return {{"error", "unavailable"}};
    settings->load();
    KConfig config(QStringLiteral("kdeglobals"));
    const auto group = config.group("General");
    const bool locked = settings->property("isAaImmutable").toBool() || config.isImmutable() || group.isImmutable();
    QJsonObject values;
    QJsonArray locks;
    for (const auto &[name, maximum, indexed] : fields) {
        const auto item = settings->findItem(QString::fromLatin1(name));
        if (!item)
            return {{"error", "unavailable"}};
        if (maximum < 0) {
            values[name] = item->property().toBool();
        } else {
            bool ok;
            const int n = item->property().toInt(&ok) - int(indexed);
            if (!ok || n < 0 || n > maximum)
                return {{"error", "unavailable"}};
            values[name] = n;
        }
        const auto key = QByteArrayView(name);
        if (locked || item->isImmutable() || (key == "subPixel" && group.isEntryImmutable("XftSubPixel"))
            || (key == "hinting" && group.isEntryImmutable("XftHintStyle")))
            locks.append(QString::fromLatin1(name));
    }
    if (args == QStringList{"--smoothing"})
        return {{"values", values}, {"locked", locks}};
    if (args.size() != 2 || args.first() != "--set-smoothing")
        return {{"error", "invalid"}};
    const auto req = QJsonDocument::fromJson(args.last().toUtf8()).object();
    if (req["before"] != values)
        return {{"error", "changed"}};
    const auto after = req["after"].toObject();
    if (after.keys() != values.keys() || (after["exclude"].toBool()
        && (after["excludeTo"].toInt() == 0 || after["excludeFrom"].toInt() > after["excludeTo"].toInt())))
        return {{"error", "invalid"}};
    for (const auto &[name, maximum, indexed] : fields) {
        const QJsonValue v = after[name];
        if (maximum < 0 ? !v.isBool() : v.toInt(-1) < 0 || v.toInt() > maximum)
            return {{"error", "invalid"}};
        if (v == values[name])
            continue;
        if (locks.contains(QString::fromLatin1(name)))
            return {{"error", "locked"}};
        auto item = settings->findItem(QString::fromLatin1(name));
        QVariant selected = maximum < 0 ? QVariant(v.toBool()) : QVariant(v.toInt() + int(indexed));
        if (!selected.convert(item->property().metaType()))
            return {{"error", "invalid"}};
        item->setProperty(selected);
    }
    if (after != values) {
        if (!writableProfile())
            return {{"error", "profile"}};
        if (!settings->save())
            return {{"error", "write"}};
        QDBusConnection::sessionBus().send(QDBusMessage::createSignal("/KDEPlatformTheme", "org.kde.KDEPlatformTheme", "refreshFonts"));
    }
    return {{"values", after}};
}
