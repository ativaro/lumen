// Narrow adapter for the installed desktop schedule model, including its policy locks.
#include "nightlight.h"
#include <KCoreConfigSkeleton>
#include <KPluginFactory>
#include <KQuickConfigModule>
#include <QCryptographicHash>
#include <QJsonDocument>
#include <QLockFile>
#include <QMetaEnum>
#include <QStandardPaths>
#include <QTime>
#include <memory>

namespace {
constexpr const char *fields[] = {"source", "sunriseStart", "sunsetStart", "transitionDuration",
                                  "automaticLocation", "manualLatitude", "manualLongitude"};

QJsonObject snapshot(KCoreConfigSkeleton &model, const QMetaEnum &sources)
{
    QJsonObject state, locked;
    for (const char *key : fields) {
        const auto *item = model.findItem(QString::fromLatin1(key));
        if (!item) return {};
        const auto value = item->property();
        if (QLatin1String(key) == "source")
            state[key] = QString::fromLatin1(sources.valueToKey(value.toInt()));
        else if (value.metaType().id() == QMetaType::QTime)
            state[key] = value.toTime().toString(Qt::ISODate);
        else
            state[key] = QJsonValue::fromVariant(value);
        locked[key] = item->isImmutable() || !model.sharedConfig()->isConfigWritable(false);
    }
    state["locked"] = locked;
    state["stamp"] = QString::fromLatin1(QCryptographicHash::hash(
        QJsonDocument(state).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256).toHex());
    return state;
}
}

QJsonObject dayNightSettings(const QJsonObject &req)
{
    const bool apply = req["op"] == "schedule-apply";
    QLockFile lock(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-day-night.lock");
    if (apply && !lock.tryLock(300)) return {{"error", "busy"}};
    const auto plugin = KPluginFactory::instantiatePlugin<KQuickConfigModule>(
        KPluginMetaData::findPluginById("plasma/kcms/systemsettings", "kcm_nighttime"));
    if (!plugin) return {{"error", "unavailable"}};
    const std::unique_ptr<KQuickConfigModule> module(plugin.plugin);
    module->load();
    auto *model = qobject_cast<KCoreConfigSkeleton *>(module->property("settings").value<QObject *>());
    if (!model) return {{"error", "unavailable"}};
    const auto index = model->metaObject()->indexOfEnumerator("Source");
    if (index < 0) return {{"error", "unavailable"}};
    const auto sources = model->metaObject()->enumerator(index);
    if (!sources.isValid()) return {{"error", "unavailable"}};
    const auto before = snapshot(*model, sources);
    if (before.isEmpty()) return {{"error", "unavailable"}};
    if (!apply) return {{"state", before}};
    if (req["stamp"] != before["stamp"]) return {{"error", "changed"}};
    const auto changes = req["changes"].toObject();
    const auto locks = before["locked"].toObject();
    if (changes.isEmpty()) return {{"error", "invalid"}};
    for (auto it = changes.begin(); it != changes.end(); ++it) {
        if (!locks.contains(it.key())) return {{"error", "invalid"}};
        if (locks[it.key()].toBool()) return {{"error", "locked"}};
        auto value = it.value().toVariant();
        if (it.key() == "source") {
            bool ok = false;
            value = sources.keyToValue(it.value().toString().toLatin1(), &ok);
            if (!ok) return {{"error", "invalid"}};
        } else if (it.key() == "sunriseStart" || it.key() == "sunsetStart") {
            value = QTime::fromString(it.value().toString(), Qt::ISODate);
            if (!value.toTime().isValid()) return {{"error", "invalid"}};
        }
        if (!model->setProperty(it.key().toLatin1(), value)) return {{"error", "invalid"}};
    }
    if (!model->save()) return {{"error", "write"}};
    model->sharedConfig()->reparseConfiguration();
    model->load();
    const auto after = snapshot(*model, sources);
    for (auto it = changes.begin(); it != changes.end(); ++it)
        if (after[it.key()] != it.value()) return {{"error", "write"}};
    return {{"state", after}};
}
