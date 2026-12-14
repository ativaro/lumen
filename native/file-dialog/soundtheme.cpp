// The two desktop-wide settings consumed by KNotifications are stored in kdeglobals.
#include "configsync.h"
#include "soundtheme.h"
#include "eventsounds.h"
#include <KConfig>
#include <KConfigGroup>
#include <QCryptographicHash>
#include <QDir>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLockFile>
#include <QMap>
#include <QRegularExpression>
#include <QSet>
#include <QStandardPaths>

namespace {
using Themes = QMap<QString, QJsonObject>;

Themes installedThemes()
{
    Themes themes;
    QSet<QString> seen;
    const auto roots = QStandardPaths::locateAll(QStandardPaths::GenericDataLocation, "sounds", QStandardPaths::LocateDirectory);
    for (const auto &root : roots) {
        for (const auto &dir : QDir(root).entryInfoList(QDir::Dirs | QDir::NoDotAndDotDot)) {
            const auto id = dir.fileName();
            const auto index = dir.filePath() + "/index.theme";
            if (seen.contains(id) || !QFileInfo(index).isReadable())
                continue;
            seen.insert(id);
            const KConfig config(index, KConfig::SimpleConfig);
            const auto group = config.group("Sound Theme");
            if (!group.exists() || group.readEntry("Hidden", false))
                continue;
            const auto display = group.readEntry("Name", id);
            const auto example = group.readEntry("Example", QString());
            static const QRegularExpression eventName(QStringLiteral("^[A-Za-z0-9][A-Za-z0-9_.-]*$"));
            themes.insert(id, {{"id", id}, {"name", id == "freedesktop" && display == "Default" ? QStringLiteral("FreeDesktop") : display},
                               {"example", eventName.match(example).hasMatch() ? example : QStringLiteral("dialog-information")}});
        }
    }
    return themes;
}

QJsonObject state(KConfig &config)
{
    const auto group = config.group("Sounds");
    const bool locked = group.isImmutable() || config.isImmutable() || !config.isConfigWritable(false);
    const KConfig personal(QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation) + "/kdeglobals", KConfig::SimpleConfig);
    const auto own = personal.group("Sounds");
    QJsonObject current{
        {"theme", group.readEntry("Theme", QStringLiteral("ocean"))},
        {"enabled", group.readEntry("Enable", true)},
        {"themeLocked", locked || group.isEntryImmutable("Theme")},
        {"enabledLocked", locked || group.isEntryImmutable("Enable")}
    };
    current["canReset"] = (own.hasKey("Theme") && !current["themeLocked"].toBool())
                       || (own.hasKey("Enable") && !current["enabledLocked"].toBool());
    config.setReadDefaults(true);
    const QJsonArray snapshot{current, own.hasKey("Enable"), own.hasKey("Theme"),
                              group.readEntry("Enable", true), group.readEntry("Theme", QStringLiteral("ocean"))};
    config.setReadDefaults(false);
    const auto digest = QCryptographicHash::hash(QJsonDocument(snapshot).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256);
    current["token"] = QString::fromLatin1(digest.toHex());
    return current;
}
}

QJsonObject soundTheme(const QStringList &args)
{
    const bool list = args == QStringList{"--sound-themes"};
    const bool preview = args.size() == 2 && args[0] == "--preview-sound-theme";
    const bool reset = args.size() == 2 && args[0] == "--reset-sound-theme";
    const bool apply = args.size() == 4 && args[0] == "--set-sound-theme" && (args[2] == "0" || args[2] == "1");
    if (!list && !preview && !reset && !apply)
        return {{"error", "invalid"}};

    const auto folder = QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation);
    QLockFile lock(folder + "/.lumen-notice-settings.lock");
    if ((reset || apply) && (!QDir().mkpath(folder) || !lock.tryLock(300)))
        return {{"error", "busy"}};
    const auto themes = installedThemes();
    if (preview) {
        const auto theme = themes.constFind(args[1]);
        if (theme == themes.cend())
            return {{"error", "missing"}};
        return previewSound(theme.value()["example"].toString(), args[1]);
    }

    KConfig config("kdeglobals");
    const auto before = state(config);
    if (!list) {
        if (args[1] != before["token"].toString())
            return {{"error", "changed"}};
        auto group = config.group("Sounds");
        if (reset) {
            if (!before["canReset"].toBool())
                return {{"error", "changed"}};
            if (!before["enabledLocked"].toBool())
                group.revertToDefault("Enable", KConfig::Notify);
            if (!before["themeLocked"].toBool())
                group.revertToDefault("Theme", KConfig::Notify);
        } else {
            const bool enable = args[2] == "1";
            const bool enableChanged = enable != before["enabled"].toBool();
            const bool themeChanged = args[3] != before["theme"].toString();
            if ((enableChanged && before["enabledLocked"].toBool()) || (themeChanged && before["themeLocked"].toBool()))
                return {{"error", "locked"}};
            if (themeChanged && !themes.contains(args[3]))
                return {{"error", "missing"}};
            if (enableChanged)
                group.writeEntry("Enable", enable, KConfig::Notify);
            if (themeChanged)
                group.writeEntry("Theme", args[3], KConfig::Notify);
        }
        if (!syncConfigNow(config))
            return {{"error", "write"}};
        config.reparseConfiguration();
    }
    const auto after = list ? before : state(config);
    if ((apply && (after["theme"].toString() != args[3] || after["enabled"].toBool() != (args[2] == "1")))
            || (reset && after["canReset"].toBool()))
        return {{"error", "changed"}};
    QJsonArray rows;
    for (const auto &row : themes)
        rows.append(row);
    return {{"state", after}, {"themes", rows}};
}
