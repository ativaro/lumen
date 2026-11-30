#include "trashbrowse.h"
#include "collectionurl.h"
#include <KIO/StatJob>
#include <QFile>
#include <QFileInfo>
#include <QHash>
#include <QJsonArray>
#include <QJsonDocument>
#include <QScopeGuard>
#include <QTemporaryFile>
#include <QTextStream>
#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace {
using Entry = KIO::UDSEntry;
QString kind(mode_t mode) {
    if (S_ISDIR(mode)) return "folder";
    if (S_ISLNK(mode)) return "link";
    return S_ISREG(mode) ? "file" : "other";
}

int fail(const QString &message) {
    QTextStream(stderr) << message << Qt::endl;
    return 1;
}

struct Root {
    QJsonObject row;
    QString backing;
};

// Start at the exact root entry provided by the per-volume trash worker. Each
// openat pins the next directory and refuses symlinks, including during renames.
int directoryFd(const Root &root, const QStringList &parts, qsizetype count) {
    int fd = open(QFile::encodeName(root.backing).constData(), O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    for (qsizetype i = 1; fd >= 0 && i < count; ++i) {
        const int next = openat(fd, QFile::encodeName(parts[i]).constData(), O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
        close(fd);
        fd = next;
    }
    return fd;
}

QString identity(const struct stat &st) {
    return QStringLiteral("%1:%2:%3:%4:%5:%6:%7").arg(st.st_dev).arg(st.st_ino).arg(st.st_size)
            .arg(st.st_mtim.tv_sec).arg(st.st_mtim.tv_nsec).arg(st.st_ctim.tv_sec).arg(st.st_ctim.tv_nsec);
}

QJsonObject childRow(const QString &name, const QString &parent, const Root &root, const struct stat &st) {
    return {{"id", name}, {"path", parent + '/' + name}, {"deleted", root.row.value("deleted")},
            {"kind", kind(st.st_mode)}, {"size", static_cast<qint64>(st.st_size)}, {"identity", identity(st)}};
}

int listChildren(const Root &root, const QStringList &parts, const QString &original, QJsonArray &out, int &omitted) {
    const int fd = directoryFd(root, parts, parts.size());
    if (fd < 0) return fail(QString::fromLocal8Bit(strerror(errno)));
    DIR *dir = fdopendir(fd);
    if (!dir) { close(fd); return fail(QString::fromLocal8Bit(strerror(errno))); }
    const auto cleanup = qScopeGuard([dir]{ closedir(dir); });
    for (;;) {
        errno = 0;
        const auto *entry = readdir(dir);
        if (!entry) return errno ? fail(QString::fromLocal8Bit(strerror(errno))) : 0;
        const QByteArray raw(entry->d_name);
        if (raw == "." || raw == "..") continue;
        const QString name = QFile::decodeName(raw);
        if (QFile::encodeName(name) != raw) {
            ++omitted;
            continue;
        }
        struct stat st{};
        if (fstatat(fd, raw.constData(), &st, AT_SYMLINK_NOFOLLOW) != 0) {
            if (errno == ENOENT) continue;
            return fail(QString::fromLocal8Bit(strerror(errno)));
        }
        out.append(childRow(name, original, root, st));
    }
}

int saveCopy(int parent, const QByteArray &name, const QString &expected, const QString &dest) {
    if (!QFileInfo(dest).isAbsolute()) return 2;
    QFile source;
    const int fd = openat(parent, name.constData(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return fail(QString::fromLocal8Bit(strerror(errno)));
    const auto cleanup = qScopeGuard([fd]{ close(fd); });
    struct stat st{};
    auto matches = [&]{
        return fstat(fd, &st) == 0 && S_ISREG(st.st_mode) &&
               identity(st) == expected;
    };
    if (!matches()) return 3;
    if (!source.open(fd, QIODevice::ReadOnly)) return fail(source.errorString());
    QTemporaryFile output(QFileInfo(dest).absolutePath() + "/.lumen-copy-XXXXXX");
    if (!output.open()) return fail(output.errorString());
    QByteArray block(1024 * 1024, Qt::Uninitialized);
    qint64 n;
    while ((n = source.read(block.data(), block.size())) > 0)
        if (output.write(block.constData(), n) != n) return fail(output.errorString());
    if (n < 0) return fail(source.errorString());
    if (!matches()) return 3;
    if (!output.flush()) return fail(output.errorString());
    if (renameat2(AT_FDCWD, QFile::encodeName(output.fileName()).constData(),
                  AT_FDCWD, QFile::encodeName(dest).constData(), RENAME_NOREPLACE) != 0)
        return errno == EEXIST ? 4 : fail(QString::fromLocal8Bit(strerror(errno)));
    output.setAutoRemove(false);
    return 0;
}
}

QJsonObject trashRow(const Entry &entry) {
    return {{"id", entry.stringValue(Entry::UDS_NAME)}, {"path", entry.stringValue(Entry::UDS_EXTRA)},
            {"deleted", entry.stringValue(Entry::UDS_EXTRA + 1)}, {"kind", kind(entry.numberValue(Entry::UDS_FILE_TYPE))},
            {"size", entry.numberValue(Entry::UDS_SIZE, -1)}};
}

int browseTrash(const QStringList &args) {
    const bool listing = args.first() == "children", copying = args.first() == "save-copy";
    const QStringList urls = args.mid(1, copying ? 1 : -1);
    if ((listing && urls.size() != 1) || (copying && args.size() != 4) || urls.isEmpty() || urls.size() > 256)
        return 2;
    QHash<QString, Root> roots;
    QJsonArray rows;
    int omitted = 0;
    for (const auto &value : urls) {
        const QUrl url(value, QUrl::StrictMode);
        if (!isTrashUrl(url)) return 2;
        const auto parts = url.path(QUrl::FullyDecoded).split('/', Qt::SkipEmptyParts);
        if (parts.isEmpty()) {
            if (listing || copying) return 2;
            rows.append(QJsonObject{{"kind","root"},{"path","trash:/"},{"size",-1}});
            continue;
        }
        const auto &top = parts.front();
        if (!roots.contains(top)) {
            QUrl topUrl("trash:/");
            topUrl.setPath('/' + top, QUrl::DecodedMode);
            auto *job = KIO::stat(topUrl, KIO::StatJob::SourceSide, KIO::StatDefaultDetails, KIO::HideProgressInfo);
            if (!job->exec()) return fail(job->errorString());
            Root root{trashRow(job->statResult()), job->statResult().stringValue(Entry::UDS_LOCAL_PATH)};
            if (!QFileInfo(root.backing).isAbsolute() || !QFileInfo(root.row.value("path").toString()).isAbsolute()) return 3;
            roots.insert(top, root);
        }
        const Root root = roots.value(top);
        const QString original = root.row.value("path").toString();
        if (listing) {
            const QString dir = parts.size() == 1 ? original : original + '/' + parts.mid(1).join('/');
            const int rc = listChildren(root, parts, dir, rows, omitted);
            if (rc) return rc;
        } else if (parts.size() == 1) {
            if (copying) return 2;
            rows.append(root.row);
        } else {
            const int fd = directoryFd(root, parts, parts.size()-1);
            if (fd < 0) return fail(QString::fromLocal8Bit(strerror(errno)));
            const auto cleanup = qScopeGuard([fd]{ close(fd); });
            const auto name = QFile::encodeName(parts.last());
            if (copying) return saveCopy(fd, name, args[2], args[3]);
            struct stat st{};
            if (fstatat(fd, name.constData(), &st, AT_SYMLINK_NOFOLLOW) != 0)
                return fail(QString::fromLocal8Bit(strerror(errno)));
            const auto parent = parts.size() == 2 ? original : original + '/' + parts.mid(1, parts.size()-2).join('/');
            rows.append(childRow(parts.last(), parent, root, st));
        }
    }
    const QJsonDocument output = listing ? QJsonDocument(QJsonObject{{"rows", rows}, {"omitted", omitted}})
                                         : QJsonDocument(rows);
    QTextStream(stdout) << output.toJson(QJsonDocument::Compact);
    return 0;
}
