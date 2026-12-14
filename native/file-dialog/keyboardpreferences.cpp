// Narrow KConfig adapter. KWin watches notifications for the Keyboard group.
#include "configsync.h"
#include "keyboardpreferences.h"
#include <KConfig>
#include <KConfigGroup>
#include <QJsonArray>
#include <QJsonDocument>
#include <array>

namespace {
struct Field {
    const char *name;
    const char *key;
    QVariant fallback;
};

const std::array<Field, 4> fields{{
    {"mode", "KeyRepeat", QStringLiteral("repeat")},
    {"delay", "RepeatDelay", 600},
    {"rate", "RepeatRate", 25.0},
    {"numLock", "NumLock", 2},
}};

QJsonObject read(KConfig &config)
{
    const auto group = config.group("Keyboard");
    const bool readOnly = !config.isConfigWritable(false);
    QJsonObject values;
    QJsonArray locked;
    for (const auto &field : fields) {
        values[field.name] = QJsonValue::fromVariant(group.readEntry(field.key, field.fallback));
        if (readOnly || group.isEntryImmutable(field.key))
            locked.append(QLatin1String(field.name));
    }
    return {{"values", values}, {"locked", locked}};
}
}

QJsonObject keyboardPreferences(const QStringList &args)
{
    KConfig config(QStringLiteral("kcminputrc"), KConfig::NoGlobals);
    auto result = read(config);
    if (args == QStringList{"--keyboard"})
        return result;
    if (args.size() != 2 || args[0] != "--set-keyboard")
        return {{"error", "invalid"}};
    const auto request = QJsonDocument::fromJson(args[1].toUtf8()).object();
    const auto changes = request["changes"].toObject();
    const auto previous = result["values"].toObject();
    if (request["before"].toObject() != previous)
        return {{"error", "changed"}};
    if (changes.isEmpty())
        return {{"error", "invalid"}};
    for (auto it = changes.begin(); it != changes.end(); ++it) {
        if (!previous.contains(it.key()) || previous[it.key()].type() != it.value().type())
            return {{"error", "invalid"}};
        if (result["locked"].toArray().contains(it.key()))
            return {{"error", "locked"}};
    }
    auto group = config.group("Keyboard");
    for (const auto &field : fields) {
        if (changes.contains(field.name))
            group.writeEntry(field.key, changes[field.name].toVariant(), KConfig::Notify);
    }
    if (!syncConfigNow(config))
        return {{"error", "write"}};
    config.reparseConfiguration();
    result = read(config);
    for (auto it = changes.begin(); it != changes.end(); ++it) {
        if (result["values"].toObject()[it.key()] != it.value())
            return {{"error", "write"}};
    }
    return result;
}
