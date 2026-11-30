// Read freedesktop icon packs in memory and publish only their declared artwork and notices.
#include "themearchive.h"
#include <KConfig>
#include <KConfigGroup>
#include <QBuffer>
#include <QCryptographicHash>
#include <QImageReader>
#include <QJsonArray>
#include <QJsonObject>
#include <QSet>
#include <QStandardPaths>
#include <QTemporaryFile>

namespace {
using namespace ThemeArchive;
struct Theme {
    QString id, prefix, title;
    QStringList directories;
};

bool describe(const QByteArray &data, Theme &theme)
{
    if (data.size() > 512 * 1024 || !data.isValidUtf8() || data.contains('\0') || data.contains("[$e]")) return false;
    QTemporaryFile temp;
    if (!temp.open() || temp.write(data) != data.size() || !temp.flush()) return false;
    KConfig manifest(temp.fileName(), KConfig::SimpleConfig);
    const auto info = manifest.group("Icon Theme");
    theme.title = info.readEntry("Name", QString()).trimmed();
    if (theme.title.isEmpty() || info.readEntry("Hidden", false)) return false;
    for (auto parent : info.readEntry("Inherits", QStringList{}))
        if (!identifier(parent.trimmed())) return false;
    auto dirs = info.readEntry("Directories", QStringList{}) + info.readEntry("ScaledDirectories", QStringList{});
    if (dirs.size() > 4096 || dirs.isEmpty()) return false;
    for (auto dir : dirs) {
        dir = dir.trimmed();
        if (!safePath(dir) || dir.startsWith('.') || dir.split('/').contains("cursors")
            || manifest.group(dir).readEntry("Size", 0) <= 0) return false;
        theme.directories.append(dir);
    }
    theme.directories.removeDuplicates();
    return true;
}

bool readableIcon(const QByteArray &data, const QString &extension)
{
    QBuffer buffer;
    buffer.setData(data);
    buffer.open(QIODevice::ReadOnly);
    QImageReader reader(&buffer, extension.toLatin1());
    const auto size = reader.size();
    if (size.isEmpty() || qint64(size.width()) * size.height() > 64 * 1024 * 1024) return false;
    reader.setScaledSize(QSize(32, 32));
    return !reader.read().isNull();
}

bool writeTheme(const Members &members, const Theme &theme, const QDir &stage)
{
    if (!save(stage, "index.theme", members.value(theme.prefix + "index.theme").data)) return false;
    QMap<QString,QString> copies;
    qsizetype outputFiles = 0;
    qint64 total = 0;
    bool hasIcons = false;
    for (const auto &dir : theme.directories) {
        const auto realDir = resolve(members, theme.prefix + dir);
        if (realDir.isEmpty()) return false;
        const auto prefix = realDir + '/';
        for (auto it = members.lowerBound(prefix); it != members.cend() && it.key().startsWith(prefix); ++it) {
            const auto name = it.key().sliced(prefix.size());
            if (name.contains('/') || name.startsWith('.')) continue;
            const auto ext = QFileInfo(name).suffix();
            const bool graphic = ext == "png" || ext == "svg" || ext == "svgz" || ext == "xpm";
            if (!graphic && ext != "icon") continue;
            if (++outputFiles > 131072) return false;
            const auto source = resolve(members, it.key());
            const auto entry = members.constFind(source);
            if (entry == members.cend() || entry->data.isEmpty()) return false;
            if (ext == "icon" && (entry->data.size() > 128 * 1024 || entry->data.contains("[$e]"))) return false;
            const QString relative = dir + '/' + name;
            if (copies.contains(source)) {
                const auto dest = stage.filePath(relative);
                if (!QDir().mkpath(QFileInfo(dest).path()) ||
                    ::link(QFile::encodeName(stage.filePath(copies.value(source))).constData(),
                           QFile::encodeName(dest).constData()) != 0) return false;
            } else {
                total += entry->data.size();
                if (total > contentLimit || !save(stage, relative, entry->data)) return false;
                copies.insert(source, relative);
                if (graphic && !hasIcons) hasIcons = readableIcon(entry->data, ext);
            }
        }
    }
    return hasIcons && saveNotices(members, theme.prefix, stage, total);
}
}

QJsonObject unpackIcons(const QStringList &args)
{
    using namespace ThemeArchive;
    const QJsonObject invalid{{"error", "invalid-package"}};
    const auto stage = QFileInfo(args[2]);
    const auto data = QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation);
    if (!stage.isAbsolute() || !stage.isDir() || stage.isSymLink() || stage.ownerId() != getuid()
        || !stage.fileName().startsWith(".lumen-style-") || stage.dir().canonicalPath() != QFileInfo(data).canonicalFilePath()
        || !QDir(stage.filePath()).isEmpty(QDir::AllEntries | QDir::Hidden | QDir::System | QDir::NoDotAndDotDot))
        return {{"error", "write"}};
    QByteArray bytes;
    if (const auto *error = readPackage(args[1], bytes)) return {{"error",error}};
    const auto digest = QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
    if (args.size() == 5 && args[4] != digest) return {{"error","changed"}};
    Members members;
    if (!readMembers(bytes,members,131072)) return invalid;
    QMap<QString, Theme> themes;
    for (auto it = members.cbegin(); it != members.cend(); ++it) {
        if (it.key().section('/', -1) != "index.theme") continue;
        auto prefix = it.key().chopped(11);
        Theme theme;
        theme.prefix = prefix;
        theme.id = prefix.isEmpty() ? packageName(args[1]) : prefix.section('/',-2,-2);
        if (!identifier(theme.id) || !describe(it->data,theme)) continue;
        if (themes.size() >= 64 || themes.contains(theme.id)) return invalid;
        themes.insert(theme.id,theme);
    }
    if (themes.isEmpty()) return invalid;
    if (themes.size() > 1 && args.size() == 3) {
        QJsonArray choices;
        for (const auto &theme : themes) choices.append(QJsonObject{{"id",theme.id},{"name",theme.title}});
        return {{"choices",choices},{"digest",digest}};
    }
    const auto choice = args.size() == 5 ? themes.constFind(args[3]) : themes.cbegin();
    if (choice == themes.cend() || !writeTheme(members,*choice,QDir(args[2]))) return invalid;
    return {{"id",choice->id}};
}
