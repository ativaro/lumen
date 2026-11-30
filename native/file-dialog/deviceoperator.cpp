#include "deviceoperator.h"
#include <QDBusConnection>
#include <QDBusMessage>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QDir>
#include <QFileInfo>
#include <algorithm>

QUrl deviceParent(QUrl url) {
    url = url.adjusted(QUrl::StripTrailingSlash);
    if (url.path().isEmpty() || url.path() == "/") {
        url.setAuthority({});
        url.setPath("/");
    } else {
        url = url.adjusted(QUrl::RemoveFilename);
    }
    return url;
}

void DeviceOperator::cdUp() {
    const auto here = logical(url());
    if (here.scheme() == "kdeconnect") setUrl(deviceParent(here), true);
    else KDirOperator::cdUp();
}

// Use the storage mounted by KDE Connect. A device filename can contain characters
// such as # and ? which must never be interpreted as another URI.
QUrl DeviceOperator::physical(const QUrl &logical) const {
    if (mountedPath.isEmpty() || logical.scheme() != "kdeconnect" || logical.host() != storage.host())
        return logical;
    const auto relative = QDir(storage.path()).relativeFilePath(logical.path());
    if (relative == ".." || relative.startsWith("../") || QDir::isAbsolutePath(relative)) return logical;
    return QUrl::fromLocalFile(QDir::cleanPath(QDir(mountedPath).filePath(relative)));
}

QUrl DeviceOperator::logical(const QUrl &actual) const {
    if (!actual.isLocalFile() || mountedPath.isEmpty()) return actual;
    const auto relative = QDir(mountedPath).relativeFilePath(actual.toLocalFile());
    if (relative == ".." || relative.startsWith("../") || QDir::isAbsolutePath(relative)) return actual;
    QUrl result(storage);
    if (relative != ".") result.setPath(storage.path() + "/" + relative);
    return result;
}

bool DeviceOperator::allows(const QUrl &url) const {
    if (!url.isLocalFile()) return true;
    const auto root = QFileInfo(mountedPath).canonicalFilePath();
    const auto path = QFileInfo(url.toLocalFile()).canonicalFilePath();
    return !root.isEmpty() && !path.isEmpty() && (path == root || path.startsWith(root + '/'));
}

void DeviceOperator::setUrl(const QUrl &url, bool clearForward) {
    const auto generation = ++request;
    const auto parts = url.path().split('/', Qt::SkipEmptyParts);
    if (url.isLocalFile()) {
        if (logical(url).isLocalFile()) {
            // History can refer to a previously visited mount. Resolve it again
            // through the owning device before returning to it.
            auto it = knownStorage.cend();
            while (it != knownStorage.cbegin()) {
                --it;
                const auto relative = QDir(it.key()).relativeFilePath(url.toLocalFile());
                if (relative == ".." || relative.startsWith("../") || QDir::isAbsolutePath(relative)) continue;
                QUrl previous = it.value();
                if (relative != ".") previous.setPath(previous.path() + "/" + relative);
                setUrl(previous, clearForward);
                return;
            }
        }
        if (logical(url).isLocalFile() || !allows(url)) {
            onError(deviceLabel("Dieser Ort liegt außerhalb des Gerätespeichers.", "This location is outside device storage."));
            return;
        }
    } else if (url.scheme() == "kdeconnect" && !url.host().isEmpty() && !parts.isEmpty()) {
        if (!isDeviceLocation(url)) return;
        const auto mapped = physical(url);
        if (mapped.isLocalFile()) {
            setUrl(mapped, clearForward);
            return;
        }
        const auto id = url.host();
        if (!std::all_of(id.begin(), id.end(), [](QChar c) { return c.isLetterOrNumber() || c == '_'; })) {
            onError(deviceLabel("Ungültige Gerätekennung.", "Invalid device identifier."));
            return;
        }
        const auto call = [id](const QString &method) {
            return QDBusMessage::createMethodCall("org.kde.kdeconnect",
                "/modules/kdeconnect/devices/" + id + "/sftp", "org.kde.kdeconnect.device.sftp", method);
        };
        auto bus = QDBusConnection::sessionBus();
        auto *mount = new QDBusPendingCallWatcher(bus.asyncCall(call("mountAndWait"), 30000), this);
        connect(mount, &QDBusPendingCallWatcher::finished, this, [=, this] {
            QDBusPendingReply<bool> ready = *mount;
            mount->deleteLater();
            if (request != generation) return;
            if (!ready.isValid() || !ready.value()) {
                onError(deviceLabel("Der Gerätespeicher ist nicht erreichbar.", "Device storage is unavailable."));
                return;
            }
            auto *dirs = new QDBusPendingCallWatcher(bus.asyncCall(call("getDirectories"), 5000), this);
            connect(dirs, &QDBusPendingCallWatcher::finished, this, [=, this] {
                QDBusPendingReply<QVariantMap> reply = *dirs;
                dirs->deleteLater();
                if (request != generation) return;
                const auto roots = reply.value().keys(parts.first());
                if (!reply.isValid() || roots.size() != 1 || !QDir::isAbsolutePath(roots.first())) {
                    onError(deviceLabel("Der freigegebene Ordner ist nicht verfügbar.", "The shared folder is unavailable."));
                    return;
                }
                storage = url;
                storage.setPath("/" + parts.first());
                mountedPath = QDir::cleanPath(roots.first());
                knownStorage.insert(mountedPath, storage);
                setUrl(physical(url), clearForward);
            });
        });
        return;
    }
    if (url.scheme() == "kdeconnect") {
        storage.clear();
        mountedPath.clear();
    }
    KDirOperator::setUrl(url, clearForward);
}
