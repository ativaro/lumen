#include "configsync.h"
#include "volumecontrols.h"
#include "eventsounds.h"
#include <KConfigGroup>
#include <KSharedConfig>
#include <QDir>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLockFile>
#include <QStandardPaths>
#include <QXmlStreamReader>

namespace {
const QStringList controls{"VolumeStep", "RaiseMaximumVolume", "AudioFeedback", "VolumeOsd",
                           "MicrophoneSensitivityOsd", "MuteOsd", "PushToTalkOsd",
                           "MutedMicrophoneReminderOsd", "DefaultOutputDeviceOsd"};

QVariantMap schemaDefaults(QFile &file)
{
    QXmlStreamReader xml(&file);
    QVariantMap result;
    QString group, key;
    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isEndElement() && xml.name() == u"group") group.clear();
        if (xml.isEndElement() && xml.name() == u"entry") key.clear();
        if (!xml.isStartElement()) continue;
        if (xml.name() == u"group")
            group = xml.attributes().value(u"name").toString();
        else if (xml.name() == u"entry" && group == "General")
            key = xml.attributes().value(u"name").toString();
        else if (xml.name() == u"default" && controls.contains(key)) {
            const auto value = xml.readElementText().trimmed();
            if (key == "VolumeStep") {
                bool ok;
                const int step = value.toInt(&ok);
                if (ok && step >= 1 && step <= 100) result[key] = step;
            } else if (value == "true" || value == "false") {
                result[key] = value == "true";
            }
        }
    }
    return xml.hasError() ? QVariantMap{} : result;
}

QVariantMap controlDefaults()
{
    QVariantMap values{{"VolumeStep", 5}, {"RaiseMaximumVolume", false}, {"AudioFeedback", true},
                       {"VolumeOsd", true}, {"MicrophoneSensitivityOsd", true}, {"MuteOsd", true}};
    QFile schema(QStandardPaths::locate(QStandardPaths::GenericDataLocation, "config.kcfg/plasmapa.kcfg"));
    if (!schema.fileName().isEmpty() && schema.open(QIODevice::ReadOnly)) {
        const auto extra = schemaDefaults(schema);
        for (auto it = extra.cbegin(); it != extra.cend(); ++it) values.insert(it.key(), it.value());
    }
    return values;
}
}

QJsonObject volumeControls(const QStringList &args)
{
    if (args == QStringList{"--volume-key-settings"}) {
        const KConfigGroup config(KSharedConfig::openConfig("plasmaparc", KConfig::NoGlobals), "General");
        const bool show = KConfigGroup(KSharedConfig::openConfig("plasmarc"), "OSD").readEntry("Enabled", true);
        const auto defaults = controlDefaults();
        const auto get = [&](const QString &key) { return config.readEntry(key, defaults.value(key)); };
        return {{"step", qBound(1, get("VolumeStep").toInt(), 100)},
                {"maximum", get("RaiseMaximumVolume").toBool() ? 150 : 100},
                {"feedback", get("AudioFeedback").toBool()}, {"osd", show && get("VolumeOsd").toBool()},
                {"microphone_osd", show && get("MicrophoneSensitivityOsd").toBool()},
                {"mute_osd", show && get("MuteOsd").toBool()}};
    }
    if (args == QStringList{"--volume-key-feedback"}) {
        QLockFile playing(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-volume-key-feedback.lock");
        if (!playing.tryLock(0)) return {{"played", false}};
        const KConfigGroup sounds(KSharedConfig::openConfig("kdeglobals"), "Sounds");
        return previewSound("audio-volume-change", sounds.readEntry("Theme", QStringLiteral("ocean")));
    }
    const bool save = args.size() == 2;
    if (args.size() != 1 && !save)
        return {{"error", "invalid"}};
    const auto folder = QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation);
    QLockFile lock(folder + "/.lumen-volume-controls.lock");
    if (save && (!QDir().mkpath(folder) || !lock.tryLock(300)))
        return {{"error", "busy"}};
    const auto config = KSharedConfig::openConfig("plasmaparc", KConfig::NoGlobals);
    KConfigGroup group(config, "General");
    const auto defaults = controlDefaults();
    QJsonObject values;
    QJsonArray locked;
    for (auto it = defaults.cbegin(); it != defaults.cend(); ++it) {
        values[it.key()] = QJsonValue::fromVariant(group.readEntry(it.key(), it.value()));
        if (group.isEntryImmutable(it.key()) || !config->isConfigWritable(false))
            locked.append(it.key());
    }
    if (save) {
        const auto delta = QJsonDocument::fromJson(args[1].toUtf8()).object();
        if (delta.isEmpty())
            return {{"error", "invalid"}};
        for (auto it = delta.begin(); it != delta.end(); ++it) {
            const auto pair = it.value().toArray();
            if (!values.contains(it.key()) || pair.size() != 2)
                return {{"error", "invalid"}};
            const auto next = pair[1];
            if (it.key() == "VolumeStep" ? next.toInt(-1) < 1 || next.toInt(-1) > 100 : !next.isBool())
                return {{"error", "invalid"}};
            if (locked.contains(it.key()))
                return {{"error", "locked"}};
            if (values[it.key()] != pair[0] && values[it.key()] != next)
                return {{"error", "changed"}};
        }
        for (auto it = delta.begin(); it != delta.end(); ++it) {
            const auto next = it.value().toArray().at(1);
            if (values[it.key()] != next)
                group.writeEntry(it.key(), next.toVariant(), KConfig::Notify);
        }
        if (!syncConfigNow(*config))
            return {{"error", "write"}};
        config->reparseConfiguration();
        for (auto it = delta.begin(); it != delta.end(); ++it) {
            values[it.key()] = QJsonValue::fromVariant(group.readEntry(it.key(), defaults[it.key()]));
            if (values[it.key()] != it.value().toArray().at(1))
                return {{"error", "changed"}};
        }
    }
    return {{"values", values}, {"locked", locked}};
}
