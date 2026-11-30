#include "places.h"
#include "collectionurl.h"
#include <KIO/ListJob>
#include <QDir>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QTextStream>
#include <QSet>

bool isDesktopPlace(const QUrl &url) {
    return (url.scheme() == "tags" || url.scheme() == "recentlyused") && validCollectionPath(url);
}

int listDesktopPlace(const QUrl &url, const QString &filter, const QStringList &members, bool onlyMembers) {
    if (!isDesktopPlace(url)) return 2;
    using Field = KIO::UDSEntry;
    const QSet<QString> requested(members.begin(), members.end());
    QJsonArray rows;
    bool limited = false;
    auto *job = KIO::listDir(url, KIO::HideProgressInfo);
    QObject::connect(job, &KIO::ListJob::entries, [&](KIO::Job *, const KIO::UDSEntryList &entries) {
        for (const auto &entry : entries) {
            const auto id = entry.stringValue(Field::UDS_NAME);
            if (id.isEmpty() || id == "." || id == ".." || id.contains('/') || id.contains(QChar::Null)) continue;
            const bool selected = requested.contains(id);
            if (onlyMembers && !selected) continue;
            auto title = entry.stringValue(Field::UDS_DISPLAY_NAME);
            if (title.isEmpty()) title = id;
            QString path = entry.stringValue(Field::UDS_LOCAL_PATH);
            if (path.isEmpty()) {
                const QUrl target(entry.contains(Field::UDS_TARGET_URL) ? entry.stringValue(Field::UDS_TARGET_URL)
                                                                        : entry.stringValue(Field::UDS_URL));
                if (target.isLocalFile() && (target.host().isEmpty() || target.host() == "localhost"))
                    path = target.path(QUrl::FullyDecoded);
            }
            if (!path.isEmpty() && (!QDir::isAbsolutePath(path) || path.contains(QChar::Null))) continue;
            const bool tag = path.isEmpty() && entry.isDir() && url.scheme() == "tags";
            if (!tag && path.isEmpty()) continue;
            if (!title.contains(filter, Qt::CaseInsensitive) && !path.contains(filter, Qt::CaseInsensitive)) continue;
            if (rows.size() >= 5000 && !selected) { limited = true; continue; }
            rows.append(QJsonObject{{"id", id}, {"title", title}, {"path", path}, {"tag", tag},
                                    {"directory", entry.isDir()}, {"accessed", entry.numberValue(Field::UDS_ACCESS_TIME, 0)}});
        }
    });
    if (!job->exec()) { QTextStream(stderr) << job->errorString(); return 1; }
    QTextStream out(stdout);
    out.setEncoding(QStringConverter::Utf8);
    out << QJsonDocument(QJsonObject{{"rows", rows}, {"limited", limited}}).toJson(QJsonDocument::Compact);
    return 0;
}
