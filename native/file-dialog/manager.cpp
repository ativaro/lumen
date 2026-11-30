#include "manager.h"
#include "devicebrowser.h"
#include "collectionurl.h"
#include <QCoreApplication>
#include <QDBusConnectionInterface>
#include <QDBusMessage>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QDir>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QProcess>
#include <QSet>
#include <QStandardPaths>
#include <QUrl>

namespace {
bool startProgram(const QString &program, const QStringList &args, const QString &startup) {
    if (program.isEmpty()) return false;
    QProcess child;
    auto env = QProcessEnvironment::systemEnvironment();
    if (!startup.isEmpty()) env.insert("DESKTOP_STARTUP_ID", startup);
    child.setProcessEnvironment(env);
    child.setProgram(program);
    child.setArguments(args);
    child.setStandardOutputFile(QProcess::nullDevice());
    child.setStandardErrorFile(QProcess::nullDevice());
    return child.startDetached();
}

// FileManager1 acknowledges dispatch. A caller can itself be the Files UI and
// synchronously waiting for this reply, so never wait for the window to respond.
bool forwardToFiles(QObject *parent, const QString &program, const QStringList &args,
                    const QStringList &locations, const QString &action, const QString &startup) {
    auto bus = QDBusConnection::sessionBus();
    auto owner = bus.interface()->serviceOwner(QStringLiteral("org.lumen.Files"));
    if (!owner.isValid() || owner.value().isEmpty()) return false;

    QJsonObject request;
    if (locations.size() == 1 && (action.isEmpty() || args.front() == "--select")) {
        request.insert("location", locations.front());
        if (!action.isEmpty()) request.insert("select", true);
    } else
        request.insert(action.isEmpty() ? "folders" : action == "--reveal-items" ? "reveal" : "properties",
                       QJsonArray::fromStringList(locations));
    auto call = QDBusMessage::createMethodCall(owner.value(), "/Application", "org.lumen.Application", "Open");
    call.setArguments({QString::fromUtf8(QJsonDocument(request).toJson(QJsonDocument::Compact))});
    auto *watcher = new QDBusPendingCallWatcher(bus.asyncCall(call, 5000), parent);
    QObject::connect(watcher, &QDBusPendingCallWatcher::finished, watcher,
                     [program, args, startup](QDBusPendingCallWatcher *done) {
        const QDBusPendingReply<bool> reply = *done;
        done->deleteLater();
        if (reply.isValid() && reply.value()) return;
        const auto error = reply.error().type();
        // Only replay when the bus confirms that no handler received the call.
        // A timeout or an explicit refusal may follow an action already taken.
        if (error == QDBusError::ServiceUnknown || error == QDBusError::UnknownObject ||
            error == QDBusError::UnknownInterface || error == QDBusError::UnknownMethod ||
            reply.error().name() == QStringLiteral("org.freedesktop.DBus.Error.NameHasNoOwner")) {
            if (startProgram(program, args, startup)) return;
        }
        qWarning("Lumen Files did not acknowledge the file manager request.");
    });
    return true;
}
}

void FileManager::ShowItems(const QStringList &uris, const QString &startup) {
    launch(uris, "--reveal-items", startup);
}
void FileManager::ShowItemProperties(const QStringList &uris, const QString &startup) {
    launch(uris, "--item-properties", startup);
}
void FileManager::ShowFolders(const QStringList &uris, const QString &startup) { launch(uris, {}, startup); }

void FileManager::launch(const QStringList &uris, const QString &action, const QString &startup) {
    if (uris.size() > 256) {
        sendErrorReply(QDBusError::LimitsExceeded, "Too many locations");
        return;
    }
    const QString files = QCoreApplication::applicationDirPath() + "/lumen-files";
    const QSet<QString> network{"smb", "sftp", "webdav", "webdavs", "dav", "davs", "ftp", "nfs"};
    const QSet<QString> virtualFolders{"trash", "recentlyused", "tags", "remote", "network"};
    QStringList locations;
    for (const auto &uri : uris) {
        const QUrl url(uri.startsWith("desktop:", Qt::CaseInsensitive) ? QString(uri).replace(' ', "%20") : uri,
                       QUrl::StrictMode);
        if (url.isValid() && url.isLocalFile() && (url.host().isEmpty() || url.host() == "localhost") &&
            QDir::isAbsolutePath(url.path()) && !url.path().contains(QChar::Null)) {
            locations << QDir::cleanPath(url.path());
        } else if (url.scheme() == "desktop" && validCollectionPath(url)) {
            const auto base = QStandardPaths::writableLocation(QStandardPaths::DesktopLocation);
            if (!QDir::isAbsolutePath(base)) {
                sendErrorReply(QDBusError::Failed, "Desktop folder is unavailable");
                return;
            }
            auto child = url.path(QUrl::FullyDecoded);
            if (child.startsWith('/')) child.remove(0, 1);
            locations << QDir::cleanPath(QDir(base).filePath(child));
        } else if (isDeviceLocation(url)) {
            locations << url.toString(QUrl::FullyEncoded);
        } else if (url.isValid() && url.password().isEmpty() && !url.userInfo().contains(':') &&
                   !url.hasFragment() && !url.hasQuery() &&
                   ((network.contains(url.scheme()) && !url.host().isEmpty()) ||
                    virtualFolders.contains(url.scheme()))) {
            if (virtualFolders.contains(url.scheme())) {
                if (!(url.scheme() == "trash" ? isTrashUrl(url) : validCollectionPath(url))) {
                    sendErrorReply(QDBusError::InvalidArgs, "Invalid desktop collection");
                    return;
                }
                locations << url.toString(QUrl::FullyEncoded);
            } else {
                // Validate the whole request before starting any application. A URI
                // segment must represent exactly one filename on the mounted filesystem.
                const auto segments = url.path(QUrl::FullyEncoded).split('/');
                for (const auto &segment : segments) {
                    const auto bytes = QByteArray::fromPercentEncoding(segment.toUtf8());
                    const auto name = QString::fromUtf8(bytes);
                    if (url.port() == 0 || !bytes.isValidUtf8() || name == "." || name == ".." ||
                        name.contains('/') || name.contains(QChar::Null)) {
                        sendErrorReply(QDBusError::InvalidArgs, "Invalid network file path");
                        return;
                    }
                }
                locations << url.toString(QUrl::FullyEncoded);
            }
        } else {
            sendErrorReply(QDBusError::InvalidArgs, "Unsupported file manager location");
            return;
        }
    }
    if (!locations.isEmpty()) {
        QStringList args;
        if (action.isEmpty() && locations.size() > 1) args << "--open-folders";
        else if (action == "--reveal-items" && locations.size() == 1 && QDir::isAbsolutePath(locations.first()))
            args << "--select";
        else if (!action.isEmpty()) args << action;
        args << "--" << locations;
        if (!forwardToFiles(this, files, args, locations, action, startup) && !startProgram(files, args, startup))
            sendErrorReply(QDBusError::Failed, "Could not open the requested file manager action");
    }
}
