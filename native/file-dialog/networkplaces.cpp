#include "collectionurl.h"
#include "devicebrowser.h"
#include <KDNSSD/RemoteService>
#include <KDNSSD/ServiceBrowser>
#include <KIO/ListJob>
#include <QCryptographicHash>
#include <QEventLoop>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMap>
#include <QSet>
#include <QTextStream>
#include <QTimer>

namespace {
bool cleanText(const QString &s) {
    return std::none_of(s.begin(), s.end(), [](QChar c) { return c.category() == QChar::Other_Control; });
}

// Only expose file transports. A desktop link or DNS record is data, never a command.
QString safeTarget(const QUrl &url) {
    if (!url.isValid() || url.userInfo().contains(':') || url.hasFragment() || url.hasQuery() ||
        url.port() == 0 || !cleanText(url.userName(QUrl::FullyDecoded)))
        return {};
    const QSet<QString> protocols{"smb", "sftp", "dav", "davs", "webdav", "webdavs", "ftp", "nfs"};
    if (url.isLocalFile()) {
        if (!url.authority().isEmpty() || !url.path().startsWith('/'))
            return {};
    } else if (!(protocols.contains(url.scheme()) && !url.host().isEmpty()) && !isDeviceLocation(url)) {
        return {};
    }
    for (const auto &segment : url.path(QUrl::FullyEncoded).split('/')) {
        const auto bytes = QByteArray::fromPercentEncoding(segment.toUtf8());
        if (!bytes.isValidUtf8() || bytes.contains('/') || bytes == "." || bytes == ".." ||
            !cleanText(QString::fromUtf8(bytes)))
            return {};
    }
    return url.toString(QUrl::FullyEncoded);
}

QString saved(QJsonArray &rows) {
    using Field = KIO::UDSEntry;
    auto *job = KIO::listDir(QUrl(QStringLiteral("remote:/")), KIO::HideProgressInfo);
    QObject::connect(job, &KIO::ListJob::entries, [&](KIO::Job *, const KIO::UDSEntryList &entries) {
        for (const auto &entry : entries) {
            const QUrl link(entry.stringValue(Field::UDS_URL));
            if (link.scheme() != "remote" || !validCollectionPath(link))
                continue;
            const auto id = link.fileName(QUrl::FullyDecoded);
            const auto title = entry.stringValue(Field::UDS_NAME);
            if (id.isEmpty() || !cleanText(id) || !cleanText(title))
                continue;
            const auto target = safeTarget(QUrl(entry.stringValue(Field::UDS_TARGET_URL), QUrl::StrictMode));
            rows.append(QJsonObject{{"id", id}, {"title", title}, {"target", target}});
        }
    });
    return job->exec() ? QString() : QStringLiteral("unavailable");
}

QString discovered(QJsonArray &rows) {
    using Browser = KDNSSD::ServiceBrowser;
    if (Browser::isAvailable() != Browser::Working)
        return QStringLiteral("offline");
    const QMap<QString, QString> types{{"_smb._tcp", "smb"},       {"_sftp-ssh._tcp", "sftp"},
                                       {"_webdav._tcp", "webdav"}, {"_webdavs._tcp", "webdavs"},
                                       {"_ftp._tcp", "ftp"},       {"_nfs._tcp", "nfs"}};
    QMap<QString, QJsonObject> services;
    QSet<QString> finished;
    QEventLoop loop;
    for (auto it = types.cbegin(); it != types.cend(); ++it) {
        const auto type = it.key(), scheme = it.value();
        auto *browser = new Browser(type, true, QStringLiteral("local"));
        browser->setParent(&loop);
        auto idOf = [type](const KDNSSD::RemoteService::Ptr &s) {
            const auto key = type.toUtf8() + '\0' + s->serviceName().toUtf8() + '\0' + s->domain().toUtf8();
            return QString::fromLatin1(QCryptographicHash::hash(key, QCryptographicHash::Sha256).toHex());
        };
        QObject::connect(
            browser, &Browser::serviceAdded, &loop, [&, scheme, idOf](const KDNSSD::RemoteService::Ptr &s) {
                if (s->hostName().isEmpty() || !s->port() || !cleanText(s->serviceName()))
                    return;
                QUrl url;
                url.setScheme(scheme);
                url.setHost(s->hostName());
                url.setPort(s->port());
                const auto raw = s->textData().value("path");
                if (!raw.isValidUtf8())
                    return;
                const auto path = QString::fromUtf8(raw);
                if (!path.isEmpty() && !path.startsWith('/'))
                    return;
                url.setPath(path.isEmpty() ? QStringLiteral("/") : path, QUrl::TolerantMode);
                const auto target = safeTarget(url), id = idOf(s);
                if (!target.isEmpty())
                    services.insert(id,
                                    QJsonObject{{"id", id}, {"title", s->serviceName()}, {"target", target}});
            });
        QObject::connect(browser, &Browser::serviceRemoved, &loop,
                         [&, idOf](const KDNSSD::RemoteService::Ptr &s) { services.remove(idOf(s)); });
        QObject::connect(browser, &Browser::finished, &loop, [&, type] {
            finished.insert(type);
            if (finished.size() == types.size())
                loop.quit();
        });
        browser->startBrowse();
    }
    QTimer::singleShot(4500, &loop, &QEventLoop::quit);
    if (finished.size() < types.size())
        loop.exec();
    for (const auto &row : services)
        rows.append(row);
    return finished.size() == types.size() ? QString() : QStringLiteral("partial");
}
} // namespace

int listNetworkPlaces(const QString &root) {
    if (root != "remote:/" && root != "network:/")
        return 2;
    QJsonArray rows;
    const auto status = root == "remote:/" ? saved(rows) : discovered(rows);
    QTextStream out(stdout);
    out.setEncoding(QStringConverter::Utf8);
    out << QJsonDocument(QJsonObject{{"rows", rows}, {"status", status}}).toJson(QJsonDocument::Compact);
    return 0;
}
