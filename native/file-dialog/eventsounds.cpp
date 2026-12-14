// Read the same component and Event/<id> groups used by desktop notification clients.
#include "configsync.h"
#include "eventsounds.h"
#include <KConfig>
#include <KConfigGroup>
#include <QCryptographicHash>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QDir>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLockFile>
#include <QMimeDatabase>
#include <QSemaphore>
#include <QSet>
#include <QStandardPaths>
#include <canberra.h>

namespace {
QJsonObject error(const char *code) { return {{"error", code}}; }

QStringList actions(const QString &raw)
{
    auto parts = raw.split('|', Qt::SkipEmptyParts);
    parts.removeAll("None");
    return parts;
}

QString setSound(const QString &raw, bool enabled)
{
    auto parts = actions(raw);
    if (parts.contains("Sound") == enabled)
        return raw;
    parts.removeAll("Sound");
    if (enabled)
        parts.append("Sound");
    return parts.isEmpty() ? QStringLiteral("None") : parts.join('|');
}

bool audioFile(const QString &path)
{
    const QFileInfo file(path);
    if (!file.isAbsolute() || !file.isFile() || !file.isReadable())
        return false;
    const auto mime = QMimeDatabase().mimeTypeForFile(path, QMimeDatabase::MatchContent);
    return mime.inherits("audio/vnd.wave") || mime.inherits("audio/x-vorbis+ogg");
}

struct Playback { QSemaphore done; int result = CA_ERROR_CANCELED; };

}

QJsonObject previewSound(const QString &sound, const QString &theme, const QString &file)
{
    if (sound.isEmpty())
        return error("missing");
    if (!file.isEmpty() && !audioFile(file))
        return error("missing");

    ca_context *ctx = nullptr;
    if (ca_context_create(&ctx) != CA_SUCCESS)
        return error("playback");
    ca_proplist *props = nullptr;
    int result = ca_proplist_create(&props);
    Playback playback;
    if (result == CA_SUCCESS) {
        ca_proplist_sets(props, CA_PROP_EVENT_ID, sound.toUtf8().constData());
        ca_proplist_sets(props, CA_PROP_CANBERRA_XDG_THEME_NAME, theme.toUtf8().constData());
        ca_proplist_sets(props, CA_PROP_CANBERRA_CACHE_CONTROL, "never");
        if (!file.isEmpty())
            ca_proplist_sets(props, CA_PROP_MEDIA_FILENAME, QFile::encodeName(file).constData());
        result = ca_context_play_full(ctx, 1, props, [](ca_context *, uint32_t, int code, void *state) {
            auto *p = static_cast<Playback *>(state);
            p->result = code;
            p->done.release();
        }, &playback);
        ca_proplist_destroy(props);
        if (result == CA_SUCCESS) {
            if (playback.done.tryAcquire(1, 6000))
                result = playback.result;
            else
                ca_context_cancel(ctx, 1);
        }
    }
    ca_context_destroy(ctx);
    return result == CA_SUCCESS ? QJsonObject{{"played", true}} : error("playback");
}

namespace {
struct Event {
    QString name, action, sound, inheritedAction, inheritedSound;
    bool actionLocked, soundLocked, localAction, localSound;
    QJsonObject row(const QString &service, const QString &id) const {
        const QJsonArray snapshot{service, id, action, sound, inheritedAction, inheritedSound,
                                  actionLocked, soundLocked, localAction, localSound};
        const auto stamp = QCryptographicHash::hash(QJsonDocument(snapshot).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256);
        const bool enabled = actions(action).contains("Sound");
        const bool inheritedEnabled = actions(inheritedAction).contains("Sound");
        const bool resetAction = localAction && !actionLocked && (enabled != inheritedEnabled || actions(action) == actions(inheritedAction));
        return {{"id",id},{"name",name},{"enabled",enabled},{"sound",sound},{"actionLocked",actionLocked},
                {"soundLocked",soundLocked},{"canReset",resetAction || (localSound && !soundLocked)},
                {"token",QString::fromLatin1(stamp.toHex())}};
    }
};

Event read(KConfig &config, const KConfig &local, const KConfig &definition, const QString &id)
{
    const QString name = "Event/" + id;
    const auto source = definition.group(name);
    const auto group = config.group(name);
    const auto own = local.group(name);
    const QString action = source.readEntry("Action", QString());
    const QString sound = source.readEntry("Sound", QString());
    const bool locked = config.isImmutable() || group.isImmutable() || definition.isImmutable() || source.isImmutable();
    Event event{source.readEntry("Name", id), group.readEntry("Action", action), group.readEntry("Sound", sound), {}, {},
                locked || group.isEntryImmutable("Action") || source.isEntryImmutable("Action"),
                locked || group.isEntryImmutable("Sound") || source.isEntryImmutable("Sound"), own.hasKey("Action"), own.hasKey("Sound")};
    config.setReadDefaults(true);
    event.inheritedAction = group.readEntry("Action", action);
    event.inheritedSound = group.readEntry("Sound", sound);
    config.setReadDefaults(false);
    return event;
}

QJsonObject change(KConfig &config, const QString &service, const QString &id, const Event &event,
                   const QJsonObject &row, const QStringList &args, const QString &theme)
{
    if (args[3] != row["token"].toString())
        return error("changed");
    const bool reset = args[0] == "--reset-event";
    const bool play = args[0] == "--preview-event";
    const QString sound = reset ? event.inheritedSound : args.last();
    if (!reset && sound != event.sound && !audioFile(sound))
        return error("missing");
    if (play) {
        const QString file = QDir::isAbsolutePath(sound) ? sound
            : QStandardPaths::locate(QStandardPaths::GenericDataLocation, "sounds/" + sound);
        return previewSound(sound, theme, file);
    }
    const bool enabled = reset ? actions(event.inheritedAction).contains("Sound") : args[4] == "1";
    if (!reset && enabled && sound.isEmpty())
        return error("missing");
    auto group = config.group("Event/" + id);
    const QString action = setSound(event.action, enabled);
    if (!config.isConfigWritable(false) || (!reset && ((action != event.action && event.actionLocked)
            || (sound != event.sound && event.soundLocked))))
        return error("locked");
    if (reset) {
        if (!event.soundLocked && event.localSound)
            group.revertToDefault("Sound");
        if (!event.actionLocked && event.localAction) {
            // Restore inheritance when possible, retaining any independently customized popup or other actions.
            if (actions(action) == actions(event.inheritedAction))
                group.revertToDefault("Action");
            else if (action != event.action)
                group.writeEntry("Action", action);
        }
    } else {
        if (action != event.action)
            group.writeEntry("Action", action);
        if (sound != event.sound)
            group.writeEntry("Sound", sound);
    }
    if (!syncConfigNow(config))
        return error("write");
    auto refresh = QDBusMessage::createSignal("/Config", "org.kde.knotification", "reparseConfiguration");
    refresh << service;
    QDBusConnection::sessionBus().send(refresh);
    return {{"saved",true}};
}
}

QJsonObject eventSounds(const QStringList &args)
{
    const bool list = args == QStringList{"--events"};
    const bool play = args.size() == 5 && args[0] == "--preview-event";
    const bool reset = args.size() == 4 && args[0] == "--reset-event";
    const bool edit = args.size() == 6 && args[0] == "--set-event" && (args[4] == "1" || args[4] == "0");
    if (!list && !play && !reset && !edit)
        return error("invalid");
    const auto directory = QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation);
    QLockFile lock(directory + "/.lumen-notice-settings.lock");
    if ((reset || edit) && (!QDir().mkpath(directory) || !lock.tryLock(300)))
        return error("busy");
    const KConfig globals("kdeglobals");
    const QString theme = globals.group("Sounds").readEntry("Theme", QStringLiteral("ocean"));
    QJsonArray services;
    QSet<QString> seen;
    for (const QString &subdir : {QStringLiteral("knotifications6"), QStringLiteral("knotifications5")}) {
        for (const auto &dir : QStandardPaths::locateAll(QStandardPaths::GenericDataLocation, subdir, QStandardPaths::LocateDirectory)) {
            for (const auto &file : QDir(dir).entryInfoList({"*.notifyrc"}, QDir::Files)) {
                const QString service = file.completeBaseName();
                if (service.isEmpty() || seen.contains(service) || (!list && args[1] != service))
                    continue;
                seen.insert(service);
                KConfig definition(subdir + '/' + file.fileName(), KConfig::NoGlobals, QStandardPaths::GenericDataLocation);
                KConfig config(file.fileName(), KConfig::NoGlobals);
                const KConfig local(directory + '/' + file.fileName(), KConfig::SimpleConfig);
                QJsonArray events;
                for (const auto &group : definition.groupList()) {
                    if (!group.startsWith("Event/") || group.size() == 6)
                        continue;
                    const QString id = group.mid(6);
                    if (!list && args[2] != id)
                        continue;
                    const auto event = read(config, local, definition, id);
                    const auto row = event.row(service, id);
                    if (!list)
                        return change(config, service, id, event, row, args, theme);
                    events.append(row);
                }
                const auto global = definition.group("Global");
                if (!events.isEmpty())
                    services.append(QJsonObject{{"id",service},{"name",global.readEntry("Name",service)},
                                                {"desktop",global.readEntry("DesktopEntry",QString())},{"events",events}});
            }
        }
    }
    if (!list)
        return error("changed");
    return {{"services",services},{"soundsEnabled",globals.group("Sounds").readEntry("Enable",true)}};
}
