// Desktop notification delivery preferences shared by Lumen and the session.
#include "configsync.h"
#include "eventsounds.h"
#include "soundtheme.h"
#include "volumecontrols.h"
#include <KApplicationTrader>
#include <KConfig>
#include <KConfigGroup>
#include <KService>
#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDir>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLockFile>
#include <QMap>
#include <QSet>
#include <QStandardPaths>
#include <cstdio>

namespace {
using Key = QPair<QString, QString>; // configuration group and identifier
struct Source {
    QString name, icon;
    QList<Key> groups;
};
using Catalogue = QMap<Key, Source>;
const QString apps = QStringLiteral("Applications");
const QString services = QStringLiteral("Services");
bool valid(const QString &id) {
    return !id.isEmpty() && id.size() <= 255 && !id.contains('/') && !id.contains(QChar::Null);
}
Catalogue catalogue(const KConfig &config) {
    Catalogue sources;
    for (const auto &app : KApplicationTrader::query([](const KService::Ptr &app) {
        return app->isApplication() && !app->noDisplay() && app->showInCurrentDesktop();
    })) {
        const auto id = app->desktopEntryName();
        if (!valid(id)) continue;
        const Key key{apps, id};
        sources.insert(key, {app->name(), app->icon(), {key}});
    }

    // An app can send ordinary desktop notices and named KDE service events.
    // Retain both identities so the same control governs both delivery paths.
    QSet<QString> seen;
    for (const auto &root : QStandardPaths::standardLocations(QStandardPaths::GenericDataLocation)) {
        for (const auto &subdir : {"knotifications6", "knotifications5"}) {
            const QDir directory(root + '/' + subdir);
            for (const auto &file : directory.entryInfoList({"*.notifyrc"}, QDir::Files)) {
                const QString id = file.completeBaseName();
                if (!valid(id) || seen.contains(id)) continue;
                seen.insert(id);
                KConfig definition(file.absoluteFilePath(), KConfig::SimpleConfig);
                const auto group = definition.group("Global");
                const QString desktop = group.readEntry("DesktopEntry", QString());
                const Key service{services, id};
                const Key key = valid(desktop) ? Key{apps, desktop} : service;
                auto &source = sources[key];
                if (source.name.isEmpty()) source.name = group.readEntry("Name", key.second);
                if (source.icon.isEmpty()) source.icon = group.readEntry("IconName", QString());
                if (!source.groups.contains(key)) source.groups.append(key);
                if (!source.groups.contains(service)) source.groups.append(service);
            }
        }
    }

    QSet<Key> covered;
    for (auto &source : sources) {
        for (const auto &group : source.groups) {
            covered.insert(group);
        }
    }
    for (const auto &group : {apps, services}) {
        for (const auto &id : config.group(group).groupList()) {
            const Key key{group,id};
            if (valid(id) && !covered.contains(key)) sources.insert(key, {id, {}, {key}});
        }
    }
    const Key other{apps, QStringLiteral("@other")};
    sources.insert(other, {{}, QStringLiteral("applications-other"), {other}});
    return sources;
}

QJsonObject read(const KConfig &config, const Key &key, const Source &source) {
    QJsonObject row{{"kind", key.first}, {"id", key.second}, {"name", source.name}, {"icon", source.icon}};
    QJsonArray version{key.first, key.second};
    for (const QString &field : {QStringLiteral("ShowPopups"), QStringLiteral("ShowInHistory")}) {
        int enabled = 0;
        bool locked = false;
        for (const auto &[section, id] : source.groups) {
            const auto group = config.group(section).group(id);
            const bool value = group.readEntry(field, true);
            const bool immutable = group.isEntryImmutable(field) || group.isImmutable() || config.isImmutable();
            if (value) ++enabled;
            locked |= immutable;
            version.append(QJsonArray{section,id,field,value,immutable});
        }
        // -1 indicates that app and service have different existing settings.
        row[field] = enabled == 0 ? 0 : enabled == source.groups.size() ? 1 : -1;
        row[field + "Locked"] = locked;
    }
    row["token"] = QString::fromLatin1(QCryptographicHash::hash(QJsonDocument(version).toJson(QJsonDocument::Compact),
                                                               QCryptographicHash::Sha256).toHex());
    return row;
}

QJsonObject run(const QStringList &args) {
    const bool edit = args.size() == 6 && args[0] == "--set";
    if (!edit && args != QStringList{"--list"}) return {{"error","invalid"}};
    const auto directory = QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation);
    if (directory.isEmpty()) return {{"error","read"}};
    QLockFile lock(directory + "/.lumen-notice-settings.lock");
    if (edit && (!QDir().mkpath(directory) || !lock.tryLock(300))) return {{"error","busy"}};
    KConfig config("plasmanotifyrc", KConfig::NoGlobals);
    const auto sources = catalogue(config);
    if (!edit) {
        QJsonArray rows;
        for (auto it = sources.cbegin(); it != sources.cend(); ++it) rows.append(read(config, it.key(), it.value()));
        return {{"sources",rows}};
    }
    const Key key{args[1],args[2]};
    const QString field = args[3];
    if ((field != "ShowPopups" && field != "ShowInHistory") || (args[4] != "0" && args[4] != "1"))
        return {{"error","invalid"}};
    const auto source = sources.constFind(key);
    if (source == sources.cend()) return {{"error","changed"}};
    const auto before = read(config,key,source.value());
    if (before["token"].toString() != args[5]) return {{"error","changed"}};
    if (before[field + "Locked"].toBool() || !config.isConfigWritable(false)) return {{"error","locked"}};
    const bool enabled = args[4] == "1";
    for (const auto &[section,id] : source->groups) {
        auto group = config.group(section).group(id);
        if (group.readEntry(field, true) != enabled)
            group.writeEntry(field, enabled, KConfig::Notify);
    }
    if (!syncConfigNow(config)) return {{"error","write"}};
    return {{"saved",true}};
}
}
int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    const auto args = app.arguments().sliced(1);
    const auto operation = args.value(0);
    QJsonObject result;
    if (operation == "--volume-controls" || operation == "--volume-key-settings" || operation == "--volume-key-feedback")
        result = volumeControls(args);
    else if (operation == "--import-sound-package")
        result = importSoundPackage(args);
    else if (operation == "--sound-themes" || operation.endsWith("-sound-theme"))
        result = soundTheme(args);
    else if (operation == "--events" || operation.endsWith("-event"))
        result = eventSounds(args);
    else
        result = run(args);
    const auto bytes = QJsonDocument(result).toJson(QJsonDocument::Compact);
    return std::fwrite(bytes.data(), 1, bytes.size(), stdout) == size_t(bytes.size()) ? 0 : 1;
}
