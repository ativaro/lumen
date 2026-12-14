#include "configsync.h"
#include "fontpreferences.h"
#include <KConfig>
#include <KConfigGroup>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QFont>
#include <QFontDatabase>
#include <QJsonArray>
#include <QJsonDocument>
#include <QMap>
#include <cmath>

namespace {
// Keys and fallback fonts follow Plasma's installed fontssettings.kcfg.
struct Role {
    const char *key;
    const char *group;
    const char *family;
    int points;
};
constexpr Role roles[] = {
    {"font", "General", "Noto Sans", 10}, {"fixed", "General", "Hack", 10},
    {"smallestReadableFont", "General", "Noto Sans", 8}, {"toolBarFont", "General", "Noto Sans", 10},
    {"menuFont", "General", "Noto Sans", 10}, {"activeFont", "WM", "Noto Sans", 10},
};

QJsonObject snapshot(KConfig &config)
{
    QJsonObject values;
    QJsonObject defaults;
    QJsonArray locked;
    for (const auto &role : roles) {
        QFont fallback(QString::fromLatin1(role.family), role.points);
        fallback.setStyleName(QStringLiteral("Regular"));
        const auto group = config.group(role.group);
        const QFont font = group.readEntry(role.key, fallback);
        values[role.key] = font.toString();
        config.setReadDefaults(true);
        defaults[role.key] = group.readEntry(role.key, fallback).toString();
        config.setReadDefaults(false);
        if (config.isImmutable() || group.isImmutable() || group.isEntryImmutable(role.key))
            locked.append(QString::fromLatin1(role.key));
    }
    return {{"values", values}, {"defaults", defaults}, {"locked", locked}};
}
}

QJsonObject fontPreferences(const QStringList &args)
{
    KConfig config(QStringLiteral("kdeglobals"));
    auto result = snapshot(config);
    if (args == QStringList{"--fonts"})
        return result;
    if (args.size() != 2 || args.first() != "--set-fonts")
        return {{"error", "invalid"}};
    const auto request = QJsonDocument::fromJson(args.last().toUtf8()).object();
    const auto changes = request["changes"].toObject();
    const auto values = result["values"].toObject();
    const auto before = request["before"].toObject();
    if (changes.isEmpty())
        return {{"error", "invalid"}};
    QMap<QString, QFont> fonts;
    auto expected = changes;
    for (auto it = changes.begin(); it != changes.end(); ++it) {
        if (!values.contains(it.key()))
            return {{"error", "invalid"}};
        if (result["locked"].toArray().contains(it.key()))
            return {{"error", "locked"}};
        if (values[it.key()] != before[it.key()])
            return {{"error", "changed"}};
        if (it.value().isNull()) {
            const auto currentDefault = result["defaults"].toObject()[it.key()].toString();
            if (request["defaults"].toObject()[it.key()] != currentDefault)
                return {{"error", "changed"}};
            expected[it.key()] = currentDefault;
        } else {
            const QString value = it.value().toString();
            QFont font;
            if (value.isEmpty() || !font.fromString(value) || font.toString() != value
                || (!std::isfinite(font.pointSizeF()) || (font.pointSizeF() <= 0 && font.pixelSize() <= 0)))
                return {{"error", "invalid"}};
            if (!QFontDatabase::hasFamily(font.family()))
                return {{"error", "missing"}};
            fonts.insert(it.key(), font);
        }
    }
    for (const auto &role : roles) {
        if (fonts.contains(role.key))
            config.group(role.group).writeEntry(role.key, fonts.value(role.key), KConfig::Notify);
        else if (changes.contains(role.key))
            config.group(role.group).revertToDefault(role.key, KConfig::Notify);
    }
    if (!syncConfigNow(config))
        return {{"error", "write"}};
    config.reparseConfiguration();
    result = snapshot(config);
    for (auto it = expected.begin(); it != expected.end(); ++it)
        if (result["values"].toObject()[it.key()] != it.value())
            return {{"error", "write"}};
    const auto refresh = QDBusMessage::createSignal("/KDEPlatformTheme", "org.kde.KDEPlatformTheme", "refreshFonts");
    result["notified"] = QDBusConnection::sessionBus().send(refresh);
    return result;
}
