// Bounded, read-only archive access for desktop theme packages.
#pragma once
#include <archive.h>
#include <archive_entry.h>
#include <QDir>
#include <QFile>
#include <QMap>
#include <QRegularExpression>
#include <QSet>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <memory>

namespace ThemeArchive {
constexpr int MiB = 1024 * 1024;
constexpr int packageLimit = 64 * MiB;
constexpr int contentLimit = 128 * MiB;
constexpr int entryLimit = 4096;

struct Member {
    QByteArray data;
    QString target;
};
using Members = QMap<QString, Member>;

inline bool identifier(const QString &value)
{
    static const QRegularExpression valid(QStringLiteral("\\A[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}\\z"));
    return valid.match(value).hasMatch();
}

inline bool safePath(const QString &path)
{
    if (path.isEmpty() || path.size() > 768 || path.contains('\\') || path.contains(QChar::ReplacementCharacter))
        return false;
    for (const auto &part : path.split('/')) {
        if (part.isEmpty() || part == "." || part == ".." || part.size() > 255)
            return false;
        for (const auto ch : part)
            if (!ch.isPrint()) return false;
    }
    return true;
}

inline QString withoutDotPrefix(QString path)
{
    while (path.startsWith("./")) path.remove(0, 2);
    return path;
}

inline bool readMembers(const QByteArray &bytes, Members &members, int maxEntries = entryLimit)
{
    std::unique_ptr<archive, decltype(&archive_read_free)> owner(archive_read_new(), archive_read_free);
    auto *reader = owner.get();
    if (!reader) return false;
    archive_read_support_format_tar(reader);
    archive_read_support_format_zip(reader);
    archive_read_support_filter_gzip(reader);
    archive_read_support_filter_bzip2(reader);
    archive_read_support_filter_xz(reader);
    archive_read_support_filter_zstd(reader);
    if (archive_read_open_memory(reader, bytes.constData(), bytes.size()) != ARCHIVE_OK) return false;
    archive_entry *entry = nullptr;
    int count = 0, total = 0, status;
    while ((status = archive_read_next_header(reader, &entry)) == ARCHIVE_OK) {
        if (++count > maxEntries || archive_entry_is_encrypted(entry) > 0) return false;
        auto path = withoutDotPrefix(QString::fromUtf8(archive_entry_pathname_utf8(entry)));
        if (archive_entry_filetype(entry) == AE_IFDIR) continue;
        if (!safePath(path) || members.contains(path)) return false;
        Member member;
        const char *hard = archive_entry_hardlink_utf8(entry);
        if (archive_entry_filetype(entry) == AE_IFLNK || hard) {
            const auto link = QString::fromUtf8(hard ? hard : archive_entry_symlink_utf8(entry));
            if (link.isEmpty() || link.startsWith('/') || link.size() > 768) return false;
            const auto base = hard ? QString() : path.left(path.lastIndexOf('/') + 1);
            member.target = QDir::cleanPath(base + link);
            if (!safePath(member.target)) return false;
        } else {
            if (archive_entry_filetype(entry) != AE_IFREG || archive_entry_size(entry) > 32 * MiB)
                return false;
            char chunk[64 * 1024];
            la_ssize_t n;
            while ((n = archive_read_data(reader, chunk, sizeof(chunk))) > 0) {
                if (total + n > contentLimit || member.data.size() + n > 32 * MiB) return false;
                member.data.append(chunk, n);
                total += n;
            }
            if (n < 0) return false;
        }
        members.insert(path, std::move(member));
    }
    return status == ARCHIVE_EOF && archive_read_close(reader) == ARCHIVE_OK;
}

// Follow archive-local aliases, including links used as whole scaled directories.
// No archive-supplied symlink or mode is installed on disk.
inline QString resolve(const Members &members, QString path)
{
    for (int hops = 0; hops < 32; ++hops) {
        bool followed = false;
        for (int end = 0; end < path.size();) {
            end = path.indexOf('/', end);
            if (end < 0) end = path.size();
            const auto link = members.constFind(path.left(end));
            if (link != members.cend() && !link->target.isEmpty()) {
                path = link->target + path.mid(end);
                if (path.size() > 768) return {};
                followed = true;
                break;
            }
            ++end;
        }
        if (!followed) return path;
    }
    return {};
}

inline bool save(const QDir &stage, const QString &name, const QByteArray &data)
{
    const auto dest = stage.filePath(name);
    QFile out(dest);
    return QDir().mkpath(QFileInfo(dest).path()) && out.open(QIODevice::NewOnly | QIODevice::WriteOnly)
        && out.write(data) == data.size() && out.flush();
}

inline bool saveNotices(const Members &members, QString parent, const QDir &stage, qint64 &total)
{
    // Archives commonly keep the licence at the enclosing repository root.
    static const QRegularExpression notice(
        R"(\A(?:(?:AUTHORS|COPYING|LICENSE|LICENCE|README)(?:[._-][A-Za-z0-9_.-]+)?|LICENSES/[A-Za-z0-9_.+-]+\.txt)\z)",
        QRegularExpression::CaseInsensitiveOption);

    QSet<QString> saved;
    for (;;) {
        for (auto it = members.lowerBound(parent); it != members.cend() && it.key().startsWith(parent); ++it) {
            const auto relative = it.key().sliced(parent.size());
            if (!notice.match(relative).hasMatch() || saved.contains(relative)) continue;
            const auto entry = members.constFind(resolve(members, it.key()));
            if (entry == members.cend()) return false;
            total += entry->data.size();
            if (total > contentLimit || !save(stage, relative, entry->data)) return false;
            saved.insert(relative);
        }
        if (parent.isEmpty()) break;
        parent.chop(1);
        parent = parent.left(parent.lastIndexOf('/') + 1);
    }
    return true;
}

inline QString packageName(const QString &path)
{
    static const QRegularExpression extension(QStringLiteral(R"(\.(?:tar(?:\.(?:gz|bz2|xz|zst))?|t(?:gz|bz2|xz)|zip)\z)"),
                                              QRegularExpression::CaseInsensitiveOption);
    return QFileInfo(path).fileName().remove(extension);
}

inline const char *readPackage(const QString &path, QByteArray &bytes)
{
    const int fd = open(QFile::encodeName(path).constData(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return "read";
    QFile input;
    if (!input.open(fd, QIODevice::ReadOnly, QFileDevice::AutoCloseHandle)) {
        close(fd);
        return "read";
    }
    struct stat statbuf;
    if (fstat(fd, &statbuf) != 0 || !S_ISREG(statbuf.st_mode) || statbuf.st_size > packageLimit)
        return "invalid-package";
    bytes = input.read(statbuf.st_size + 1);
    if (bytes.isEmpty() || bytes.size() != statbuf.st_size || input.error() != QFileDevice::NoError)
        return "invalid-package";
    return nullptr;
}
}
