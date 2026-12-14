// Query installed desktop applications and update the selected user association.
#include "configsync.h"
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
#include <QMimeDatabase>
#include <QProcess>
#include <QSet>
#include <QStandardPaths>
#include <algorithm>
#include <cstdio>

namespace {
using Service = KService::Ptr;
const QString terminal = QStringLiteral("terminal");
const QString browser = QStringLiteral("browser");
const QString defaults = QStringLiteral("Default Applications");

QStringList types(const QString &role) {
    if (role == browser) return {"x-scheme-handler/http", "x-scheme-handler/https"};
    if (role == terminal) return {terminal};
    if (role == "images") return {"image/jpeg", "image/png", "image/webp"};
    if (role == "music") return {"audio/mpeg", "audio/flac", "audio/ogg"};
    if (role == "video") return {"video/mp4", "video/webm"};
    if (role == "archives") return {"application/zip", "application/x-tar", "application/x-compressed-tar"};
    const QStringList schemes{"x-scheme-handler/mailto", "x-scheme-handler/tel", "x-scheme-handler/geo"};
    if (schemes.contains(role)) return {role};
    const auto type = QMimeDatabase().mimeTypeForName(role);
    if (type.isValid() && !type.isDefault() && type.name() == role) return {role};
    return {};
}

struct Choice {
    QString directory;
    QString role;
    QStringList mimeTypes;

    QString file() const {
        if (role == terminal) return QStringLiteral("kdeglobals");
        // Desktop-specific defaults take precedence over the generic user file.
        // Only create a desktop override when an existing one shadows this edit.
        const auto desktops = qEnvironmentVariable("XDG_CURRENT_DESKTOP").toLower().split(':', Qt::SkipEmptyParts);
        QString first;
        for (const auto &desktop : desktops) {
            if (desktop.contains('/') || desktop == "." || desktop == "..") continue;
            const auto path = directory + '/' + desktop + "-mimeapps.list";
            if (first.isEmpty()) first = path;
            KConfig config(path, KConfig::SimpleConfig);
            const auto group = config.group(defaults);
            for (const auto &mime : mimeTypes)
                if (!group.readXdgListEntry(mime).isEmpty()) return first;
        }
        return directory + "/mimeapps.list";
    }

    KService::List candidates() const {
        auto visible = [](const Service &app) {
            return app && app->isApplication() && !app->noDisplay() && !app->exec().isEmpty();
        };
        if (role == terminal)
            return KApplicationTrader::query([&](const Service &app) {
                return visible(app) && app->categories().contains("TerminalEmulator");
            });
        auto choices = KApplicationTrader::queryByMimeType(mimeTypes.first(), visible);
        for (const auto &mime : mimeTypes.sliced(1)) {
            QSet<QString> supported;
            for (const auto &app : KApplicationTrader::queryByMimeType(mime, visible)) supported.insert(app->storageId());
            choices.removeIf([&](const Service &app) { return !supported.contains(app->storageId()); });
        }
        return choices;
    }

    QJsonObject state(const KService::List &choices) const {
        KConfig config(file(), role == terminal ? KConfig::NoGlobals : KConfig::SimpleConfig);
        auto group = config.group(role == terminal ? QStringLiteral("General") : defaults);
        QJsonArray current, options, input;
        input.append(config.name());
        for (const auto &type : mimeTypes) {
            QString id, name;
            if (role == terminal) {
                id = group.readEntry("TerminalService", QStringLiteral("org.kde.konsole.desktop"));
                const auto cmd = group.readEntry("TerminalApplication", QStringLiteral("konsole"));
                const auto app = KService::serviceByStorageId(id);
                name = app ? app->name() : cmd;
                if (!group.hasKey("TerminalService") && cmd != "konsole") { id.clear(); name = cmd; }
                input.append(cmd);
            } else {
                const auto app = KApplicationTrader::preferredService(type);
                if (app) { id = app->storageId(); name = app->name(); }
                input.append(QJsonArray::fromStringList(group.readXdgListEntry(type)));
            }
            current.append(QJsonObject{{"type", type}, {"id", id}, {"name", name}});
        }
        input.append(current);
        for (const auto &app : choices)
            options.append(QJsonObject{{"id", app->storageId()}, {"name", app->name()}, {"icon", app->icon()}});
        const auto token = QCryptographicHash::hash(QJsonDocument(input).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256).toHex();
        return {{"current", current}, {"choices", options}, {"token", QString::fromLatin1(token)}};
    }

    bool write(const Service &app) const {
        KConfig config(file(), KConfig::NoGlobals);
        const bool term = role == terminal;
        auto group = config.group(term ? QStringLiteral("General") : defaults);
        if (config.isImmutable() || group.isImmutable()) return false;
        if (term) {
            if (group.isEntryImmutable("TerminalService") || group.isEntryImmutable("TerminalApplication")) return false;
            group.writeEntry("TerminalApplication", app->exec());
            group.writeEntry("TerminalService", app->storageId());
        } else {
            for (const auto &type : mimeTypes) if (group.isEntryImmutable(type)) return false;
            for (const auto &type : mimeTypes) {
                auto list = group.readXdgListEntry(type);
                list.removeAll(app->storageId());
                list.prepend(app->storageId());
                group.writeXdgListEntry(type, list);
            }
        }
        return syncConfigNow(config);
    }
};

int respond(const QJsonObject &result) {
    const auto bytes = QJsonDocument(result).toJson(QJsonDocument::Compact);
    return std::fwrite(bytes.data(), 1, bytes.size(), stdout) == size_t(bytes.size()) ? 0 : 1;
}

bool syncFolderIntegration() {
    QProcess child;
    child.setProcessChannelMode(QProcess::ForwardedErrorChannel);
    child.start(QCoreApplication::applicationDirPath() + "/lumen-files-integration", {"sync"});
    if (!child.waitForStarted(1000)) return false;
    if (!child.waitForFinished(4500)) {
        child.kill();
        child.waitForFinished(1000);
        return false;
    }
    return child.exitStatus() == QProcess::NormalExit && child.exitCode() == 0;
}
}

int main(int argc, char **argv) {
    QCoreApplication application(argc, argv);
    const auto args = application.arguments();
    const bool edit = args.size() == 5 && args[1] == "--set";
    if (!edit && !(args.size() == 3 && args[1] == "--list")) return 2;
    Choice choice{QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation), args[2], types(args[2])};
    if (choice.mimeTypes.isEmpty() || choice.directory.isEmpty()) return 2;
    QLockFile lock(choice.directory + "/.lumen-default-apps.lock");
    if (edit && (!QDir().mkpath(choice.directory) || !lock.tryLock(300)))
        return respond({{"error", "busy"}});
    const auto choices = choice.candidates();
    const auto state = choice.state(choices);
    if (!edit) return respond(state);
    if (state["token"].toString() != args[4]) return respond({{"error", "changed"}});
    const auto selected = std::find_if(choices.begin(), choices.end(), [&](const Service &app) {
        return app->storageId() == args[3];
    });
    if (selected == choices.end()) return respond({{"error", "missing"}});
    // Reapply the chooser for the effective folder default without turning an
    // inherited default into a permanent per-user override.
    const bool folders = choice.role == "inode/directory";
    const bool alreadyChosen = folders && state["current"].toArray().first().toObject()["id"] == args[3];
    if (!alreadyChosen && !choice.write(*selected)) return respond({{"error", "write"}});
    if (folders && !syncFolderIntegration())
        return respond({{"saved", true}, {"fileIntegrationPending", true}});
    return respond({{"saved", true}});
}
