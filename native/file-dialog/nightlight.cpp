// Use the installed KConfigXT model to preserve policy, defaults and enum encoding.
#include "nightlight.h"
#include <KCoreConfigSkeleton>
#include <KPluginFactory>
#include <KPluginMetaData>
#include <KQuickConfigModule>
#include <QCoreApplication>
#include <QCryptographicHash>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLockFile>
#include <QMetaProperty>
#include <QStandardPaths>
#include <memory>

namespace {
struct Field {
    const char *item;
    const char *property;
    const char *permission;
};
constexpr Field fields[] = {
    {"Active", "active", "ActiveEnabled"}, {"Mode", "mode", "ModeEnabled"},
    {"DayTemperature", "dayTemperature", nullptr}, {"NightTemperature", "nightTemperature", "NightTemperatureEnabled"}
};

QJsonObject values(KCoreConfigSkeleton &settings)
{
    QJsonObject state, locks;
    for (const auto &[item, name, permission] : fields) {
        const auto *value = settings.findItem(item);
        if (!value) return {};
        state[name] = QJsonValue::fromVariant(value->property());
        const auto *policy = permission ? settings.findItem(permission) : nullptr;
        locks[name] = value->isImmutable() || !settings.sharedConfig()->isConfigWritable(false)
            || (policy && !policy->property().toBool());
    }
    state["locked"] = locks;
    const auto index = settings.metaObject()->indexOfProperty("mode");
    if (index < 0) return {};
    const auto modes = settings.metaObject()->property(index).enumerator();
    if (!modes.isValid()) return {};
    QJsonObject availableModes;
    for (const char *key : {"Constant", "DarkLight"}) {
        bool found = false;
        const int mode = modes.keyToValue(key, &found);
        if (found) availableModes[key] = mode;
    }
    if (availableModes.isEmpty()) return {};
    state["modes"] = availableModes;
    const auto stamp = QCryptographicHash::hash(QJsonDocument(state).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256);
    state["stamp"] = QString::fromLatin1(stamp.toHex());
    return state;
}
}

QJsonObject nightLightSettings(const QJsonObject &req)
{
    const bool apply = req.value("op") == "night-apply";
    QLockFile lock(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-night-light.lock");
    if (apply && !lock.tryLock(300)) return {{"error", "busy"}};
    const auto meta = KPluginMetaData::findPluginById("plasma/kcms/systemsettings", "kcm_nightlight");
    const auto factory = KPluginFactory::instantiatePlugin<KQuickConfigModule>(meta);
    if (!factory) return {{"error", "unavailable"}};
    std::unique_ptr<KQuickConfigModule> module(factory.plugin);
    QCoreApplication::processEvents();
    module->load();
    auto *settings = qobject_cast<KCoreConfigSkeleton *>(module->property("nightLightSettings").value<QObject *>());
    if (!settings) return {{"error", "unavailable"}};
    const auto before = values(*settings);
    if (before.isEmpty()) return {{"error", "unavailable"}};
    if (!apply) return {{"state", before}};
    if (req["stamp"] != before["stamp"]) return {{"error", "changed"}};
    const auto changes = req["changes"].toObject();
    if (changes.isEmpty()) return {{"error", "invalid"}};
    const auto modes = before["modes"].toObject();
    for (auto it = changes.begin(); it != changes.end(); ++it) {
        const auto key = it.key();
        const auto value = it.value();
        const int number = value.toInt(-1);
        bool valid = false;
        if (key == "active")
            valid = value.isBool();
        else if (key == "mode")
            valid = number >= 0 && (value == modes.value("Constant") || value == modes.value("DarkLight"));
        else if (key == "dayTemperature" || key == "nightTemperature")
            valid = number >= 1000 && number <= 6500;
        if (!valid) return {{"error", "invalid"}};
        if (before["locked"].toObject().value(key).toBool()) return {{"error", "locked"}};
    }
    for (const auto &field : fields) {
        if (changes.contains(field.property) && !settings->setProperty(field.property, changes[field.property].toVariant()))
            return {{"error", "unavailable"}};
    }
    if (!settings->save()) return {{"error", "write"}};
    settings->sharedConfig()->reparseConfiguration();
    settings->load();
    const auto after = values(*settings);
    for (auto it = changes.begin(); it != changes.end(); ++it)
        if (after[it.key()] != it.value()) return {{"error", "write"}};
    return {{"state", after}};
}
