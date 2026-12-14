#include "configsync.h"
#include <KConfig>
#include <KConfigGroup>
#include <KDesktopFile>
#include <KPluginMetaData>
#include <KRunner/RunnerManager>
#include <QCoreApplication>
#include <QDir>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLocale>
#include <QLockFile>
#include <QSet>
#include <QStandardPaths>
#include <algorithm>
#include <cstdio>

namespace {
QJsonObject error(const QString &code)
{
    return {{"error", code}};
}

QList<KPluginMetaData> visibleModules()
{
    const auto offers = KRunner::RunnerManager::runnerMetaDataList();
    QList<KPluginMetaData> modules;
    QSet<QString> seen;
    for (const auto &offer : offers) {
        const auto id = offer.pluginId();
        if (!offer.isValid() || id.isEmpty() || seen.contains(id)) {
            continue;
        }
        seen.insert(id);
        if (offer.isHidden()) {
            continue;
        }
        // KF converts D-Bus desktop entries into plugin metadata and omits their visibility flags.
        if (offer.fileName().endsWith(QLatin1String(".desktop"))) {
            KDesktopFile desktop(offer.fileName());
            if (desktop.noDisplay() || desktop.desktopGroup().readEntry("Hidden", false)) {
                continue;
            }
        }
        modules.append(offer);
    }
    std::sort(modules.begin(), modules.end(), [](const auto &left, const auto &right) {
        const int order = QString::localeAwareCompare(left.name(), right.name());
        return order == 0 ? left.pluginId() < right.pluginId() : order < 0;
    });
    return modules;
}

// The RunnerManager excludes kdeglobals when deciding which modules load. Milou
// and Plasma Search include its defaults and policy for the favorites list.
struct Settings {
    KConfig plugins{QStringLiteral("krunnerrc"), KConfig::NoGlobals};
    KConfig favorites{QStringLiteral("krunnerrc"), KConfig::FullConfig};
};

const QStringList defaultFavorites{"krunner_sessions", "krunner_powerdevil", "krunner_services", "krunner_systemsettings"};

QJsonObject snapshot(Settings &settings)
{
    const auto modules = visibleModules();
    auto &config = settings.plugins;
    config.reparseConfiguration();
    settings.favorites.reparseConfiguration();
    const auto group = config.group(QStringLiteral("Plugins"));
    const auto favoritesGroup = settings.favorites.group(QStringLiteral("Plugins")).group("Favorites");
    const auto favorites = favoritesGroup.readEntry("plugins", defaultFavorites);
    const bool favoritesWritable = !favoritesGroup.isEntryImmutable("plugins") && settings.favorites.isConfigWritable(false);
    const bool writable = config.isConfigWritable(false);
    QJsonArray rows;
    for (const auto &module : modules) {
        const auto id = module.pluginId();
        const auto key = id + QStringLiteral("Enabled");
        QString reason;
        if (group.isEntryImmutable(key)) {
            reason = QStringLiteral("policy");
        } else if (!writable) {
            reason = QStringLiteral("read-only");
        } else if (favorites.contains(id)) {
            reason = QStringLiteral("favorite");
        }
        const bool enabled = module.isEnabled(group);
        config.setReadDefaults(true);
        const bool defaultEnabled = module.isEnabled(group);
        config.setReadDefaults(false);
        rows.append(QJsonObject{{"id", id}, {"name", module.name()}, {"description", module.description()},
                                {"icon", module.iconName()}, {"enabled", enabled}, {"defaultEnabled", defaultEnabled},
                                {"immutable", !reason.isEmpty()}, {"lockedReason", reason}});
    }
    return {{"modules", rows}, {"favorites", QJsonArray::fromStringList(favorites)}, {"favoritesWritable", favoritesWritable}};
}

QJsonObject findModule(const QJsonObject &catalog, const QString &id)
{
    const auto rows = catalog.value("modules").toArray();
    for (const auto &row : rows) {
        const auto module = row.toObject();
        if (module.value("id").toString() == id) {
            return module;
        }
    }
    return {};
}

QJsonObject commit(Settings &settings, KConfig &changed)
{
    if (!syncConfigNow(changed)) {
        changed.markAsClean();
        return error("write-failed");
    }
    return snapshot(settings);
}

QJsonObject setModule(Settings &settings, const QJsonObject &current, const QJsonObject &target, bool expected, bool wanted)
{
    const auto id = target.value("id").toString();
    if (target.value("immutable").toBool()) {
        return error("locked");
    }
    if (target.value("enabled").toBool() != expected) {
        return error("stale");
    }
    if (wanted == expected) {
        return current;
    }
    auto group = settings.plugins.group(QStringLiteral("Plugins"));
    const auto key = id + QStringLiteral("Enabled");
    if (wanted == target.value("defaultEnabled").toBool()) {
        group.revertToDefault(key, KConfig::Notify);
    } else {
        group.writeEntry(key, wanted, KConfig::Notify);
    }
    const auto result = commit(settings, settings.plugins);
    if (result.contains("error")) {
        return result;
    }
    const auto confirmed = findModule(result, id);
    if (confirmed.isEmpty() || confirmed.value("enabled").toBool() != wanted) {
        return error("stale");
    }
    return result;
}

QJsonObject setFavorite(Settings &settings, const QJsonObject &current, const QJsonObject &target,
                        const QString &action, const QJsonArray &expected)
{
    if (!current.value("favoritesWritable").toBool()) {
        return error("locked");
    }
    if (current.value("favorites").toArray() != expected) {
        return error("stale");
    }
    const auto id = target.value("id").toString();
    QStringList order;
    for (const auto &entry : expected) {
        order.append(entry.toString());
    }
    const auto index = order.indexOf(id);
    if (order.count(id) > 1) {
        return error("ambiguous");
    }
    if (action == "add") {
        if (index >= 0) {
            return current;
        }
        if (!target.value("enabled").toBool()) {
            return error("disabled");
        }
        order.append(id);
    } else if (action == "remove") {
        if (index < 0) {
            return current;
        }
        order.removeAt(index);
    } else {
        if (index < 0) {
            return error("stale");
        }
        const int step = action == "up" ? -1 : 1;
        qsizetype next = index + step;
        while (next >= 0 && next < order.size()) {
            const auto &candidate = order.at(next);
            if (!findModule(current, candidate).isEmpty() && order.indexOf(candidate) == next) {
                break;
            }
            next += step;
        }
        if (next < 0 || next >= order.size()) {
            return error("boundary");
        }
        if (order.count(order.at(next)) > 1) {
            return error("ambiguous");
        }
        order.swapItemsAt(index, next);
    }
    auto group = settings.favorites.group(QStringLiteral("Plugins")).group("Favorites");
    settings.favorites.setReadDefaults(true);
    const auto inherited = group.readEntry("plugins", defaultFavorites);
    settings.favorites.setReadDefaults(false);
    if (order == inherited) {
        group.revertToDefault("plugins", KConfig::Notify);
    } else {
        group.writeEntry("plugins", order, KConfig::Notify);
    }
    const auto saved = commit(settings, settings.favorites);
    if (saved.contains("error")) {
        return saved;
    }
    if (findModule(saved, id).isEmpty() || saved.value("favorites").toArray() != QJsonArray::fromStringList(order)) {
        return error("stale");
    }
    return saved;
}

QJsonObject edit(const QStringList &args, const QJsonArray &expectedFavorites = {})
{
    const QDir directory(QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation));
    if (!directory.mkpath(QStringLiteral("."))) {
        return error("write-failed");
    }
    QLockFile lock(directory.filePath(QStringLiteral(".lumen-runner-modules.lock")));
    if (!lock.tryLock(1000)) {
        return error(lock.error() == QLockFile::LockFailedError ? "busy" : "write-failed");
    }

    Settings settings;
    const auto current = snapshot(settings);
    const auto target = findModule(current, args[1]);
    if (target.isEmpty()) {
        return error("not-found");
    }
    if (args[0] == "--favorite") {
        return setFavorite(settings, current, target, args[2], expectedFavorites);
    }
    return setModule(settings, current, target, args[2] == "true", args[3] == "true");
}
}

int main(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    const auto language = qgetenv("LUMEN_LANGUAGE");
    if (language == "en" || language == "de") {
        qputenv("LANGUAGE", language);
        QLocale::setDefault(QLocale(QString::fromLatin1(language)));
    }
    const QStringList args = app.arguments().mid(1);
    const QStringList booleans{"true", "false"};
    QJsonObject result;
    int status = 0;
    if (args == QStringList{"--list"}) {
        Settings settings;
        result = snapshot(settings);
    } else if (args.size() == 4 && args[0] == "--set" && !args[1].isEmpty()
               && booleans.contains(args[2]) && booleans.contains(args[3])) {
        result = edit(args);
    } else if (args.size() == 4 && args[0] == "--favorite" && !args[1].isEmpty()
               && QStringList{"add", "remove", "up", "down"}.contains(args[2])) {
        const auto document = QJsonDocument::fromJson(args[3].toUtf8());
        const auto expected = document.array();
        if (document.isArray() && std::all_of(expected.begin(), expected.end(), [](const auto &id) { return id.isString(); })) {
            result = edit(args, expected);
        } else {
            result = error("invalid");
            status = 2;
        }
    } else {
        result = error("invalid");
        status = 2;
    }
    const auto output = QJsonDocument(result).toJson(QJsonDocument::Compact) + '\n';
    return std::fwrite(output.constData(), 1, output.size(), stdout) == size_t(output.size()) ? status : 1;
}
