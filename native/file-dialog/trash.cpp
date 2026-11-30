#include "trashbrowse.h"
#include "collectionurl.h"
// Lumen's Files view uses the same per-volume trash worker as Plasma.
#include <KIO/ListJob>
#include <KIO/RestoreJob>
#include <KIO/SimpleJob>
#include <KIO/StatJob>
#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QTextStream>

using Entry = KIO::UDSEntry;

static int failure(const QString &reason) {
    QTextStream(stderr) << reason << Qt::endl;
    return 1;
}

int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    const auto args = app.arguments().mid(1);
    const QUrl root(QStringLiteral("trash:/"));
    if (!args.isEmpty() && (args.first() == "children" || args.first() == "inspect" || args.first() == "save-copy"))
        return browseTrash(args);
    if (args == QStringList{"list"}) {
        QJsonArray rows;
        auto *job = KIO::listDir(root, KIO::HideProgressInfo);
        QObject::connect(job, &KIO::ListJob::entries, [&](KIO::Job *, const KIO::UDSEntryList &entries) {
            for (const auto &entry : entries) {
                auto row = trashRow(entry);
                if (!row["path"].toString().isEmpty()) rows.append(row);
            }
        });
        if (!job->exec()) return failure(job->errorString());
        QTextStream(stdout) << QJsonDocument(rows).toJson(QJsonDocument::Compact);
        return 0;
    }
    if ((args.size() != 4 && args.size() != 5) || args.front() != "restore") return 2;
    const auto &id = args[1];
    if (id.isEmpty() || id == "." || id == ".." || id.contains('/')) return 2;
    QUrl url = root;
    url.setPath('/' + id, QUrl::DecodedMode);
    if (!isTrashUrl(url)) return 2;
    auto *stat = KIO::stat(url, KIO::StatJob::SourceSide, KIO::StatDefaultDetails, KIO::HideProgressInfo);
    if (!stat->exec()) return failure(stat->errorString());
    const auto row = trashRow(stat->statResult());
    const auto original = row["path"].toString();
    if (!QDir::isAbsolutePath(original) || original != args[2] || row["deleted"].toString() != args[3])
        return 3; // The item changed since the list was opened.
    QString target = original;
    if (args.size() == 5) {
        const auto name = args[4];
        if (name.isEmpty() || name == "." || name == ".." || name.contains('/')) return 2;
        target = QFileInfo(original).dir().filePath(name);
    }
    if (QFileInfo::exists(target) || QFileInfo(target).isSymLink()) return 4;
    KIO::Job *job = args.size() == 4
        ? static_cast<KIO::Job *>(KIO::restoreFromTrash({url}, KIO::HideProgressInfo))
        : static_cast<KIO::Job *>(KIO::rename(url, QUrl::fromLocalFile(target), KIO::HideProgressInfo));
    if (!job->exec()) {
        if (job->error() == KIO::ERR_FILE_ALREADY_EXIST || job->error() == KIO::ERR_DIR_ALREADY_EXIST) return 4;
        return failure(job->errorString());
    }
    return 0;
}
