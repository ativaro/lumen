// Decode a local Xcursor package into an unpublished directory owned by the caller.
// Archive paths, permissions and link objects are never extracted.
#include "themearchive.h"
#include <QCryptographicHash>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonObject>
#include <QSet>
#include <QStandardPaths>
#include <algorithm>

namespace {
using namespace ThemeArchive;

bool save(const QDir &stage, const QString &relative, const QByteArray &bytes)
{
    QFile file(stage.filePath(relative));
    return QDir().mkpath(QFileInfo(file).path())
        && file.open(QIODevice::WriteOnly | QIODevice::NewOnly)
        && file.write(bytes) == bytes.size() && file.flush();
}

QByteArray identity(const QByteArray &source, const QString &id, QString &name)
{
    if (source.size() > 128 * 1024 || !source.isValidUtf8() || source.contains('\0')) return {};
    static const QRegularExpression field(QStringLiteral(R"(\A(?:Name|Comment)(?:\[[A-Za-z0-9_@.\-]+\])?\z)"));
    QByteArray result("[Icon Theme]\n");
    bool group = false;
    for (auto raw : source.split('\n')) {
        const auto line = raw.trimmed();
        if (line.startsWith('[')) { group = line == "[Icon Theme]"; continue; }
        const auto eq = line.indexOf('=');
        if (!group || eq < 1 || line.size() > 4096) continue;
        const auto key = line.left(eq).trimmed();
        const auto val = line.sliced(eq + 1).trimmed();
        if (key == "Inherits") {
            QStringList parents;
            for (const auto &parent : QString::fromUtf8(val).split(',', Qt::SkipEmptyParts)) {
                if (!identifier(parent.trimmed())) return {};
                parents.append(parent.trimmed());
            }
            result += "Inherits=" + parents.join(',').toUtf8() + '\n';
        } else if (field.match(QString::fromLatin1(key)).hasMatch()) {
            result += key + '=' + val + '\n';
            if (key == "Name") name = QString::fromUtf8(val);
        }
    }
    if (name.isEmpty()) { name = id; result += "Name=" + id.toUtf8() + '\n'; }
    return result;
}

bool importDirectory(const QString &path)
{
    if (path.isEmpty()) return false;
    const QFileInfo info(path);
    if (!info.isAbsolute() || !info.isDir() || info.isSymLink()) return false;
    const auto parent = info.dir().canonicalPath();
    const QStringList roots = {QDir::homePath() + "/.icons", QDir::homePath() + "/.local/share/icons",
                              QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation) + "/icons"};
    return std::any_of(roots.cbegin(), roots.cend(), [&](const QString &root) {
        const QFileInfo staging(root + "/.lumen-cursor-imports");
        return !QFileInfo(root).isSymLink() && !staging.isSymLink() && staging.canonicalFilePath() == parent;
    }) && QDir(path).isEmpty(QDir::AllEntries | QDir::Hidden | QDir::System | QDir::NoDotAndDotDot);
}

bool stageTheme(const Members &members, const QString &prefix, const QByteArray &index, const QDir &stage)
{
    if (!importDirectory(stage.path()) || !save(stage, "index.theme", index)) return false;
    const auto cursorPrefix = prefix + "cursors/";
    static const QRegularExpression notice(QStringLiteral(
        R"(\A(?:(?:COPYING|LICENSE|README)(?:[.\-_][A-Za-z0-9_.-]+)?|LICENSES/[A-Za-z0-9_.-]+\.txt)\z)"),
        QRegularExpression::CaseInsensitiveOption);
    qint64 expanded = 0;
    QMap<QString, QString> published;
    for (auto it = members.lowerBound(prefix); it != members.end() && it.key().startsWith(prefix); ++it) {
        const auto relative = it.key().sliced(prefix.size());
        const bool cursor = it.key().startsWith(cursorPrefix)
            && identifier(it.key().sliced(cursorPrefix.size()));
        if (!cursor && !notice.match(relative).hasMatch()) continue;
        auto source = it;
        int depth = 0;
        while (!source->target.isEmpty()) {
            if (++depth > 32 || !source->target.startsWith(cursor ? cursorPrefix : prefix)) return false;
            source = members.constFind(source->target);
            if (source == members.cend()) return false;
        }
        if (cursor && !source->data.startsWith("Xcur")) return false;
        // Preserve common aliases without duplicating animated cursor frames on disk.
        if (cursor && published.contains(source.key())) {
            if (::link(QFile::encodeName(stage.filePath(published.value(source.key()))).constData(),
                       QFile::encodeName(stage.filePath(relative)).constData()) != 0) return false;
        } else {
            expanded += source->data.size();
            if (expanded > contentLimit || !save(stage, relative, source->data)) return false;
            if (cursor) published.insert(source.key(), relative);
        }
    }
    return !published.isEmpty();
}
}

QJsonObject cursorPackage(const QJsonObject &req)
{
    using namespace ThemeArchive;
    QByteArray bytes;
    const auto path = req.value("path").toString();
    const QJsonObject invalid{{"error", "invalid-package"}};
    if (const auto *failure = readPackage(path, bytes)) return {{"error", failure}};
    const auto token = QString::fromLatin1(QCryptographicHash::hash(bytes, QCryptographicHash::Sha256).toHex());
    const bool chosen = req.contains("token");
    if (chosen && req.value("token").toString() != token) return {{"error", "changed"}};
    Members members;
    if (!readMembers(bytes, members)) return invalid;
    QSet<QString> found;
    QJsonArray choices;
    for (auto it = members.cbegin(); it != members.cend(); ++it) {
        const auto name = it.key().section('/', -1);
        if (name != "left_ptr" && name != "default") continue;
        if (it.key().section('/', -2, -2) != "cursors") continue;
        const auto prefix = it.key().chopped(name.size() + 8);
        if (found.contains(prefix)) continue;
        found.insert(prefix);
        if (found.size() > 64) return invalid;
        const auto id = prefix.isEmpty() ? packageName(path) : prefix.section('/', -2, -2);
        if (!identifier(id) || id == "default") continue;
        QString title;
        const auto index = identity(members.value(prefix + "index.theme").data, id, title);
        if (index.isEmpty()) continue;
        if (chosen && req.value("key").toString() == prefix) {
            if (!stageTheme(members, prefix, index, QDir(req.value("stage").toString()))) return invalid;
            return {{"id", id}};
        }
        choices.append(QJsonObject{{"id", id}, {"name", title}, {"key", prefix}});
    }
    if (chosen || choices.isEmpty()) return invalid;
    return {{"themes", choices}, {"token", token}};
}
