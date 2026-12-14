// Commit the selected fields together using the session's KConfig policies.
#include "configsync.h"
#include "toolbarpreferences.h"
#include <KConfig>
#include <KConfigGroup>
#include <KToolBar>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QJsonArray>
#include <QJsonDocument>

namespace {
struct Field {
    const char *name;
    const char *group;
    const char *key;
    bool isFlag;
};
constexpr Field fields[] = {
    {"main", "Toolbar style", "ToolButtonStyle", false},
    {"secondary", "Toolbar style", "ToolButtonStyleOtherToolbars", false},
    {"buttons", "KDE", "ShowIconsOnPushButtons", true},
    {"menus", "KDE", "ShowIconsInMenuItems", true},
};

QJsonObject snapshot(const KConfig &config)
{
    QJsonObject values;
    QJsonArray locked;
    for (const auto &field : fields) {
        const auto group = config.group(field.group);
        values[field.name] = field.isFlag ? QJsonValue(group.readEntry(field.key, true))
                                          : QJsonValue(group.readEntry(field.key, QStringLiteral("TextBesideIcon")));
        if (config.isImmutable() || group.isImmutable() || group.isEntryImmutable(field.key))
            locked.append(QLatin1String(field.name));
    }
    return {{"values", values}, {"locked", locked}};
}
}

QJsonObject toolbarPreferences(const QStringList &args)
{
    KConfig config(QStringLiteral("kdeglobals"));
    auto result = snapshot(config);
    if (args == QStringList{"--toolbars"})
        return result;
    if (args.size() != 2 || args.first() != "--set-toolbars")
        return {{"error", "invalid"}};
    const auto request = QJsonDocument::fromJson(args[1].toUtf8()).object();
    const auto patch = request["changes"].toObject();
    const auto expected = request["before"].toObject();
    const auto values = result["values"].toObject();
    const auto locked = result["locked"].toArray();
    if (patch.isEmpty())
        return {{"error", "invalid"}};
    for (auto it = patch.begin(); it != patch.end(); ++it) {
        if (!values.contains(it.key()) || it.value().type() != values[it.key()].type())
            return {{"error", "invalid"}};
        if (locked.contains(it.key()))
            return {{"error", "locked"}};
        if (values[it.key()] != expected[it.key()])
            return {{"error", "changed"}};
    }
    for (const auto &field : fields) {
        if (!patch.contains(field.name))
            continue;
        auto group = config.group(field.group);
        if (field.isFlag)
            group.writeEntry(field.key, patch[field.name].toBool(), KConfig::Notify);
        else
            group.writeEntry(field.key, patch[field.name].toString(), KConfig::Notify);
    }
    if (!syncConfigNow(config))
        return {{"error", "write"}};
    config.reparseConfiguration();
    result = snapshot(config);
    for (auto it = patch.begin(); it != patch.end(); ++it) {
        if (result["values"].toObject()[it.key()] != it.value())
            return {{"error", "write"}};
    }
    auto change = QDBusMessage::createSignal("/KGlobalSettings", "org.kde.KGlobalSettings", "notifyChange");
    change << 3 << 7; // SettingsChanged, SETTINGS_STYLE
    result["notified"] = QDBusConnection::sessionBus().send(change);
    KToolBar::emitToolbarStyleChanged();
    return result;
}
