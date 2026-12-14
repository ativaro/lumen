// Read session policy and render isolated previews with the installed Qt/KF libraries.
#include "configsync.h"
#include <KConfig>
#include <KConfigGroup>
#include <KIconTheme>
#include <KIconLoader>
#include <KSharedDataCache>
#include <QDir>
#include <QStandardPaths>

QJsonObject unpackIcons(const QStringList &args);
#include <QBuffer>
#include <QFile>
#include <QGuiApplication>
#include <QIcon>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPixmap>
#include <QSet>

static QJsonObject state()
{
    KConfig config(QStringLiteral("kdeglobals"));
    const KConfigGroup icons = config.group("Icons");
    return {{"theme", icons.readEntry("Theme", QStringLiteral("breeze"))},
            {"locked", config.isImmutable() || icons.isImmutable() || icons.isEntryImmutable("Theme")}};
}

// Resolve the requested design explicitly. Some KDE platform plugins bind
// QIcon::fromTheme to the live session even in a separate offscreen process.
static QPixmap sample(const QString &id, const QString &icon)
{
    QStringList pending{id, QStringLiteral("hicolor")};
    QSet<QString> seen;
    while (!pending.isEmpty()) {
        const QString name = pending.takeFirst();
        if (seen.contains(name))
            continue;
        seen.insert(name);
        const KIconTheme theme(name);
        if (!theme.isValid())
            continue;
        const auto path = theme.iconPathByName(icon, 96, KIconLoader::MatchBest);
        if (!path.isEmpty()) {
            const auto image = QIcon(path).pixmap(96, 96);
            if (!image.isNull())
                return image;
        }
        pending = theme.inherits() + pending;
    }
    return {};
}

static QJsonObject query(const QStringList &args)
{
    if (args == QStringList{"--state"}) return {{"state",state()}};
    if ((args.size() == 3 || args.size() == 5) && args[0] == "--unpack") return unpackIcons(args);

    const auto installed = KIconTheme::list();
    if (args == QStringList{"--list"}) {
        const QString user = QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation) + "/icons";
        const QString legacy = QDir::homePath() + "/.icons";
        QStringList roots{legacy, user};
        for (const auto &dir : QStandardPaths::standardLocations(QStandardPaths::GenericDataLocation))
            roots.append(dir + "/icons");
        roots.append(QIcon::themeSearchPaths());
        roots.removeDuplicates();
        QSet<QString> occupied, inherited;
        QMap<QString, QSet<QString>> locations;
        QSet<QString> aliasTargets;
        for (const auto &root : roots) {
            if (root.startsWith(':') || !QDir::isAbsolutePath(root)) continue;
            for (const auto &item : QDir(root).entryInfoList(QDir::Dirs | QDir::NoDotAndDotDot)) {
                const auto name = item.fileName();
                occupied.insert(name);
                const auto resolved = item.canonicalFilePath();
                locations[name].insert(resolved);
                if (item.isSymLink()) aliasTargets.insert(resolved);
                const auto index = item.filePath() + "/index.theme";
                if (!QFileInfo(index).isFile()) continue;
                const auto parents = KConfig(index,KConfig::SimpleConfig).group("Icon Theme").readEntry("Inherits",QStringList{});
                for (const auto &parent : parents) inherited.insert(parent.trimmed());
            }
        }
        QJsonArray themes;
        for (const auto &id : installed) {
            const KIconTheme theme(id);
            if (!theme.isValid() || theme.isHidden()) continue;
            const auto path = QDir::cleanPath(theme.dir());
            const auto parent = QFileInfo(path).absolutePath();
            const bool personal = parent == user || parent == legacy;
            const bool protect = !personal || inherited.contains(id) || locations.value(id).size() != 1
                || aliasTargets.contains(QFileInfo(path).canonicalFilePath()) || QFileInfo::exists(path + "/cursors")
                || QFileInfo::exists(path + "/cursor.theme");
            themes.append(QJsonObject{{"id",id},{"name",theme.name()},{"directory",path},
                                      {"personalRoot",parent},{"protected",protect}});
        }
        return {{"state",state()},{"themes",themes},{"userRoot",user},{"occupied",QJsonArray::fromStringList(occupied.values())}};
    }
    if (args.size() == 3 && args[0] == "--apply") {
        const auto before = QJsonDocument::fromJson(args[2].toUtf8()).object();
        const auto now = state();
        if (now.value("locked").toBool()) return {{"error","locked"}};
        if (now != before || !installed.contains(args[1])) return {{"error","changed"}};
        const KIconTheme selected(args[1]);
        if (!selected.isValid() || selected.isHidden()) return {{"error","missing"}};
        KConfig config("kdeglobals");
        config.group("Icons").writeEntry("Theme",args[1],KConfig::Normal | KConfig::Notify);
        if (!syncConfigNow(config) || state().value("theme").toString() != args[1]) return {{"error","write"}};
        KIconTheme::reconfigure();
        KSharedDataCache::deleteCache(QStringLiteral("icon-cache"));
        for (int group = 0; group < KIconLoader::LastGroup; ++group)
            KIconLoader::emitChange(static_cast<KIconLoader::Group>(group));
        return {{"state",state()}};
    }
    if (args.size() != 2 || args[0] != "--preview" || !installed.contains(args[1]))
        return {{"error", "missing"}};
    const KIconTheme theme(args[1]);
    if (!theme.isValid() || theme.isHidden())
        return {{"error", "missing"}};

    QJsonArray images;
    for (const auto *name : {"folder", "text-x-generic", "user-trash"}) {
        const auto image = sample(args[1], QString::fromLatin1(name));
        QBuffer buffer;
        buffer.open(QIODevice::WriteOnly);
        if (!image.isNull() && image.save(&buffer, "PNG"))
            images.append(QString::fromLatin1(buffer.data().toBase64()));
        else
            images.append(QJsonValue::Null);
    }
    return {{"images", images}};
}

int main(int argc, char **argv)
{
    QStringList args;
    for (int i = 1; i < argc; ++i)
        args.append(QString::fromLocal8Bit(argv[i]));
    int appArgc = 1;
    QGuiApplication app(appArgc, argv);
    const auto bytes = QJsonDocument(query(args)).toJson(QJsonDocument::Compact);
    QFile output;
    return output.open(stdout, QIODevice::WriteOnly) && output.write(bytes) == bytes.size() ? 0 : 1;
}
