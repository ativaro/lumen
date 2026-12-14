// Manage the XDG autostart entries used by the user's desktop login.
#include "configsync.h"
#include <KApplicationTrader>
#include <KConfigGroup>
#include <KDesktopFile>
#include <KService>
#include <KShell>
#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDir>
#include <QDBusConnection>
#include <QDBusConnectionInterface>
#include <QDBusMessage>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLockFile>
#include <QSet>
#include <QStandardPaths>
#include <QTemporaryDir>
#include <algorithm>
#include <cstdio>
#include <fcntl.h>

namespace {
const QByteArray disabled("[Desktop Entry]\nType=Application\nHidden=true\n");
const QByteArray linkKey("X-Lumen-RestoreLink=");
using Hash = QCryptographicHash;
QString fingerprint(const QJsonArray &input) {
    return QString::fromLatin1(Hash::hash(QJsonDocument(input).toJson(QJsonDocument::Compact), Hash::Sha256).toHex());
}
bool validId(const QString &id) {
    return id.endsWith(".desktop") && id.size() > 8 && !id.contains('/') && !id.contains(QChar::Null);
}
QByteArray content(const QString &path) {
    if (!QFileInfo(path).isFile()) return {};
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly)) return {};
    return file.readAll();
}
QStringList directories() {
    auto paths = QStandardPaths::standardLocations(QStandardPaths::GenericConfigLocation);
    for (auto &path : paths) path = QDir::cleanPath(path + "/autostart");
    paths.removeDuplicates();
    return paths;
}
QString restoredLink(const QByteArray &data) {
    const auto prefix = disabled + linkKey;
    if (!data.startsWith(prefix) || !data.endsWith('\n')) return {};
    const auto encoded = data.sliced(prefix.size(), data.size() - prefix.size() - 1);
    const auto target = QByteArray::fromBase64(encoded);
    if (target.isEmpty() || target.contains('\0') || target.toBase64() != encoded) return {};
    return QFile::decodeName(target);
}
QString identity(const QString &file) {
    return fingerprint({file, QFileInfo(file).readSymLink(), QString::fromLatin1(Hash::hash(content(file), Hash::Sha256).toHex())});
}
// Other desktops also write single-key user masks to disable a packaged entry.
bool simpleMask(QByteArray bytes) {
    bytes.replace("\r\n", "\n");
    const auto fields = bytes.trimmed().split('\n');
    return fields == QList<QByteArray>{"[Desktop Entry]", "Hidden=true"} || bytes == disabled;
}
// Build the replacement beside the destination. rename replaces a symlink itself;
// opening the destination for output could otherwise edit the installed application.
bool replace(const QString &dest, const QByteArray &data, const QString &link, bool createOnly) {
    QTemporaryDir stage(QFileInfo(dest).absolutePath() + "/.lumen-autostart-XXXXXX");
    if (!stage.isValid()) return false;
    const QString path = stage.filePath("entry");
    if (!link.isEmpty()) {
        if (!QFile::link(link, path)) return false;
    } else {
        QFile file(path);
        if (!file.open(QIODevice::NewOnly | QIODevice::WriteOnly) || file.write(data) != data.size() || !file.flush()) return false;
        file.close();
    }
    return ::renameat2(AT_FDCWD, QFile::encodeName(path).constData(), AT_FDCWD,
                       QFile::encodeName(dest).constData(), createOnly ? RENAME_NOREPLACE : 0) == 0;
}
struct Entry {
    QString id, local, inherited, source, restoreLink, token;
    bool personal = false;
    bool userMask = false;
    bool enabled = false;
    bool editable = false;
    QJsonObject row;
};

// Exec values have Desktop Entry argument escaping in addition to KConfig's string escaping.
QString scriptCommand(const QString &path) {
    QString arg = path;
    arg.replace('\\', "\\\\").replace('"', "\\\"").replace('$', "\\$").replace('`', "\\`").replace('%', "%%");
    return "/usr/bin/env -- \"" + arg + '"';
}

QString scriptTarget(const QString &command) {
    KShell::Errors error;
    const auto words = KShell::splitArgs(command, KShell::NoOptions, &error);
    if (error != KShell::NoError) return {};
    if (words.size() == 3 && words[0] == "/usr/bin/env" && words[1] == "--")
        return QString(words[2]).replace("%%", "%");
    if (words.size() == 1 && QDir::isAbsolutePath(words[0])) return words[0];
    return {};
}

Entry entry(const QStringList &dirs, const QString &id) {
    Entry e;
    e.id = id;
    e.local = dirs.first() + '/' + id;
    e.personal = QFileInfo(e.local).exists() || QFileInfo(e.local).isSymLink();
    for (const auto &dir : dirs.sliced(1)) {
        const QString path = dir + '/' + id;
        if (QFileInfo(path).isFile()) { e.inherited = path; break; }
    }
    const auto effective = e.personal ? e.local : e.inherited;
    if (effective.isEmpty()) return e;
    e.source = effective;
    auto unavailable = [&] {
        e.token = fingerprint({id, identity(effective), e.source});
        e.row = {{"id", id}, {"name", id}, {"icon", "application-x-desktop"}, {"enabled", false},
                 {"personal", e.personal}, {"inherited", !e.inherited.isEmpty()}, {"internal", !e.personal},
                 {"conditional", false}, {"reason", "unavailable"}, {"canToggle", false},
                 {"canRemove", e.personal && (QFileInfo(e.local).isFile() || QFileInfo(e.local).isSymLink())}, {"token", e.token}};
        return e;
    };
    if (!QFileInfo(effective).isFile()) return unavailable();
    const auto bytes = content(effective);
    KDesktopFile actual(effective);
    const auto original = actual.desktopGroup();
    e.enabled = !original.readEntry("Hidden", false);
    if (e.personal && !QFileInfo(e.local).isSymLink() && !e.enabled) {
        e.restoreLink = restoredLink(bytes);
        e.userMask = simpleMask(bytes);
        if (!e.restoreLink.isEmpty()) e.source = QDir(dirs.first()).absoluteFilePath(e.restoreLink);
        else if (!original.hasKey("Exec") && !e.inherited.isEmpty()) e.source = e.inherited;
    }
    if (!QFileInfo(e.source).isFile()) return unavailable();
    KDesktopFile file(e.source);
    const auto g = file.desktopGroup();
    const bool available = QFileInfo(e.source).isFile() && file.hasApplicationType() && !g.readEntry("Exec", QString()).isEmpty();
    const auto only = g.readXdgListEntry("OnlyShowIn"), except = g.readXdgListEntry("NotShowIn");
    const auto desktops = qEnvironmentVariable("XDG_CURRENT_DESKTOP").split(':', Qt::SkipEmptyParts);
    bool matches = only.isEmpty();
    for (const auto &desktop : desktops) if (only.contains(desktop)) matches = true;
    for (const auto &desktop : desktops) if (except.contains(desktop)) matches = false;
    QString reason;
    if (!available || !file.tryExec()) reason = "unavailable";
    else if (g.readEntry("X-systemd-skip", false) || g.hasKey("X-GNOME-Autostart-Phase")) reason = "session";
    else if (!matches) reason = "other-desktop";
    else if (file.isImmutable() || g.isEntryImmutable("Hidden") || actual.isImmutable() || original.isEntryImmutable("Hidden")) reason = "managed";
    else if (e.source != effective && e.restoreLink.isEmpty() && !e.userMask) reason = "override";
    else if (!e.enabled && QFileInfo(effective).isSymLink()) reason = "managed";
    else if (!e.personal && !e.enabled) reason = "managed";
    else if (e.userMask && !e.inherited.isEmpty() && g.readEntry("Hidden", false)) reason = "managed";
    e.editable = reason.isEmpty();
    e.token = fingerprint({e.id, effective, identity(effective), e.inherited.isEmpty() ? QString() : identity(e.inherited),
                           e.source == effective ? QString() : identity(e.source), reason});
    const bool conditional = !g.readEntry("AutostartCondition", QString()).isEmpty()
        || !g.readEntry("X-KDE-autostart-condition", QString()).isEmpty();
    e.row = {{"id", id}, {"name", file.readName().isEmpty() ? id : file.readName()}, {"icon", file.readIcon()},
             {"enabled", e.enabled}, {"personal", e.personal}, {"inherited", !e.inherited.isEmpty()},
             {"systemMask", e.userMask && !e.inherited.isEmpty() && e.editable},
             {"internal", !e.personal && (g.readEntry("NoDisplay", false) || !matches || !available || reason == "session")},
             {"conditional", conditional}, {"reason", reason}, {"canToggle", e.editable},
             {"canRemove", e.personal && !actual.isImmutable() && !original.isEntryImmutable("Hidden")
                           && (QFileInfo(e.local).isSymLink() || QFileInfo(e.local).isFile())}, {"token", e.token}};
    if (e.personal && g.readEntry("X-KDE-AutostartScript", false)) {
        const auto command = g.readEntry("Exec", QString());
        const auto target = scriptTarget(command);
        e.row.insert("script", true);
        e.row.insert("path", target.isEmpty() ? command : target);
        e.row.insert("missing", !target.isEmpty() && (!QFileInfo(target).isFile() || !QFileInfo(target).isExecutable()));
    }
    return e;
}

QStringList ids(const QStringList &dirs) {
    QStringList names;
    for (const auto &dir : dirs)
        names.append(QDir(dir).entryList({"*.desktop"}, QDir::Files | QDir::System | QDir::Hidden));
    names.removeDuplicates();
    return names;
}
KService::List installed() {
    return KApplicationTrader::query([](const KService::Ptr &app) {
        return app->isApplication() && !app->noDisplay() && app->showInCurrentDesktop() && !app->exec().isEmpty()
            && validId(app->storageId()) && QFileInfo(app->entryPath()).isFile();
    });
}
// The accelerator resolves service launchers using KService::serviceByStorageId.
bool shortcutId(const QString &id) {
    return validId(id) && !id.startsWith('.') && !id.contains('|') && !id.contains('\\')
        && std::none_of(id.cbegin(), id.cend(), [](QChar ch) { return ch.category() == QChar::Other_Control; });
}
bool shortcutApp(const KService::Ptr &app) {
    if (!app || !app->isValid() || app->isDeleted() || !app->isApplication()
        || app->terminal() || app->noDisplay() || !app->showInCurrentDesktop()
        || !shortcutId(app->storageId()) || !QFileInfo(app->entryPath()).isFile()) return false;
    KDesktopFile file(app->entryPath());
    const auto group = file.desktopGroup();
    const QString type = group.readEntry("X-KDE-GlobalShortcutType", QString());
    return file.readType() == "Application" && !file.noDisplay() && !group.readEntry("Hidden", false)
        // KIO 6.32 ApplicationLauncherJob still requires nonempty parsed Exec
        // arguments even for D-Bus activation, including KGlobalAccel launches.
        && !app->exec().isEmpty()
        && !group.readEntry("X-KDE-GlobalAccel-CommandShortcut", false)
        && (type.isEmpty() || type == "Application") && file.tryExec()
        && KDesktopFile::isAuthorizedDesktopFile(app->entryPath());
}
QJsonObject shortcutRow(const KService::Ptr &app) {
    // Loading a service for the first time also enables any shortcut defaults
    // shipped for its other actions (KServiceActionComponent::loadSettings).
    const auto actions = app->actions();
    const bool defaults = !app->property<QString>("X-KDE-Shortcuts").isEmpty()
        || std::any_of(actions.cbegin(), actions.cend(), [](const KServiceAction &action) {
            return !action.property<QString>("X-KDE-Shortcuts").isEmpty();
        });
    return {{"id", app->storageId()}, {"name", app->name()}, {"icon", app->icon()}, {"defaults", defaults}};
}
QSet<QString> registeredPaths(const QStringList &dirs, const QStringList &names) {
    QSet<QString> paths;
    for (const auto &id : names) {
        const auto e = entry(dirs, id);
        if (validId(id) && !e.source.isEmpty()) paths.insert(QFileInfo(e.source).canonicalFilePath());
    }
    return paths;
}
QString appToken(const KService::Ptr &app) {
    return fingerprint({app->storageId(), identity(app->entryPath())});
}
bool toggle(const Entry &e) {
    if (!e.editable) return false;
    if (!e.enabled && !e.restoreLink.isEmpty()) return replace(e.local, {}, e.restoreLink, false);
    if (!e.enabled && e.userMask && !e.inherited.isEmpty()) return QFile::remove(e.local);
    if (!e.personal) return replace(e.local, disabled, {}, true);
    if (QFileInfo(e.local).isSymLink()) {
        const auto target = QFile::encodeName(QFileInfo(e.local).readSymLink());
        return replace(e.local, disabled + linkKey + target.toBase64() + '\n', {}, false);
    }
    KDesktopFile file(e.local);
    file.desktopGroup().writeEntry("Hidden", e.enabled);
    return syncConfigNow(file);
}
QJsonObject result(bool saved) {
    if (!saved) return {{"error", "write"}};
    // A user manager can survive logout. Rerun its generators so it also sees
    // the edited entry when the next graphical session starts.
    const auto bus = QDBusConnection::sessionBus();
    const QString service = QStringLiteral("org.freedesktop.systemd1");
    if (bus.interface() && bus.interface()->isServiceRegistered(service).value()) {
        auto reload = QDBusMessage::createMethodCall(service, "/org/freedesktop/systemd1", service + ".Manager", "Reload");
        reload.setAutoStartService(false);
        if (bus.call(reload, QDBus::Block, 3500).type() == QDBusMessage::ErrorMessage)
            return {{"saved", true}, {"reloadPending", true}};
    }
    return {{"saved", true}};
}
QJsonObject addScript(const QStringList &dirs, const QString &path) {
    const QFileInfo source(path);
    if (!source.isAbsolute() || !source.isFile() || !source.isExecutable()) return {{"error", "executable"}};
    for (const auto c : path) if (c.category() == QChar::Other_Control || c == '\\' || c == '$' || c == '`')
        return {{"error", "login-path"}};
    const QString destId = "lumen-script-" + fingerprint({path}).left(32) + ".desktop";
    if (!QDir().mkpath(dirs.first())) return {{"error", "write"}};
    QLockFile lock(dirs.first() + "/.lumen.lock");
    if (!lock.tryLock(300)) return {{"error", "busy"}};
    const auto names = ids(dirs);
    if (names.contains(destId)) return {{"error", "exists"}};
    for (const auto &id : names) {
        const auto row = entry(dirs, id).row;
        if (row["script"].toBool() && QFileInfo(row["path"].toString()).canonicalFilePath() == source.canonicalFilePath())
            return {{"error", "exists"}};
    }
    QTemporaryDir stage(dirs.first() + "/.lumen-autostart-XXXXXX");
    if (!stage.isValid()) return {{"error", "write"}};
    const QString tmp = stage.filePath("entry.desktop");
    KDesktopFile desktop(tmp);
    auto group = desktop.desktopGroup();
    group.writeEntry("Type", "Application");
    group.writeEntry("Name", source.fileName());
    group.writeEntry("Icon", "application-x-executable-script");
    group.writeEntry("Exec", scriptCommand(path));
    group.writeEntry("X-KDE-AutostartScript", true);
    if (!syncConfigNow(desktop)) return {{"error", "write"}};
    const QString dest = dirs.first() + '/' + destId;
    auto reply = result(::renameat2(AT_FDCWD, QFile::encodeName(tmp).constData(), AT_FDCWD,
                                   QFile::encodeName(dest).constData(), RENAME_NOREPLACE) == 0);
    if (reply["saved"].toBool()) reply.insert("id", destId);
    return reply;
}
QJsonObject run(const QStringList &args) {
    if (args == QStringList{"--shortcut-applications"}) {
        QJsonArray apps;
        for (const auto &app : KApplicationTrader::query(shortcutApp)) apps.append(shortcutRow(app));
        return {{"apps", apps}};
    }
    if (args.size() == 2 && args[0] == "--shortcut-application") {
        if (!shortcutId(args[1])) return {{"error", "missing"}};
        const auto app = KService::serviceByStorageId(args[1]);
        if (!shortcutApp(app) || app->storageId() != args[1]) return {{"error", "missing"}};
        return shortcutRow(app);
    }
    const auto dirs = directories();
    if (dirs.isEmpty()) return {{"error", "read"}};
    if (args.size() == 2 && args[0] == "--add-script") return addScript(dirs, args[1]);
    const auto names = ids(dirs);
    if (args == QStringList{"--list"}) {
        QJsonArray rows;
        for (const auto &id : names) if (validId(id)) rows.append(entry(dirs, id).row);
        return {{"entries", rows}};
    }
    if (args == QStringList{"--apps"}) {
        QJsonArray apps;
        const auto existing = registeredPaths(dirs, names);
        for (const auto &app : installed())
            if (!names.contains(app->storageId()) && !existing.contains(QFileInfo(app->entryPath()).canonicalFilePath()))
                apps.append(QJsonObject{{"id", app->storageId()}, {"name", app->name()}, {"icon", app->icon()}, {"token", appToken(app)}});
        return {{"apps", apps}};
    }
    if (args.size() != 3 || !validId(args[1])) return {{"error", "invalid"}};
    const auto action = args[0], id = args[1], expected = args[2];
    if (action != "--add" && action != "--enable" && action != "--disable" && action != "--remove") return {{"error", "invalid"}};
    if (!QDir().mkpath(dirs.first())) return {{"error", "write"}};
    QLockFile lock(dirs.first() + "/.lumen.lock");
    if (!lock.tryLock(300)) return {{"error", "busy"}};
    const auto e = entry(dirs, id);
    bool saved;
    if (action == "--add") {
        if (e.personal || !e.inherited.isEmpty()) return {{"error", "changed"}};
        for (const auto &app : installed()) {
            if (app->storageId() != id || appToken(app) != expected) continue;
            if (registeredPaths(dirs, ids(dirs)).contains(QFileInfo(app->entryPath()).canonicalFilePath()))
                return {{"error", "changed"}};
            saved = replace(dirs.first() + '/' + id, {}, app->entryPath(), true);
            return result(saved);
        }
        return {{"error", "changed"}};
    }
    if (e.row.isEmpty() || e.token != expected) return {{"error", "changed"}};
    if (action == "--remove") saved = e.row["canRemove"].toBool() && QFile::remove(e.local);
    else saved = e.enabled != (action == "--enable") && toggle(e);
    return result(saved);
}
}
int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    const auto bytes = QJsonDocument(run(app.arguments().sliced(1))).toJson(QJsonDocument::Compact);
    return std::fwrite(bytes.data(), 1, bytes.size(), stdout) == size_t(bytes.size()) ? 0 : 1;
}
