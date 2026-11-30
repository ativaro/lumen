// Import one freedesktop sound theme. Archive paths and links are never extracted.
#include "soundtheme.h"
#include "themearchive.h"
#include <KConfig>
#include <KConfigGroup>
#include <QBuffer>
#include <QCryptographicHash>
#include <QDir>
#include <QJsonArray>
#include <QMap>
#include <QRegularExpression>
#include <algorithm>
#include <memory>
#include <QStandardPaths>
#include <QTemporaryDir>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace {
using namespace ThemeArchive;

struct Theme {
    QString id, key, prefix, name;
    QMap<QString, QByteArray> files;
};

bool readTheme(const Members &members, const QString &key, const QString &basename, Theme &theme)
{
    theme.key = key;
    theme.prefix = key.left(key.lastIndexOf('/') + 1);
    theme.id = theme.prefix.isEmpty() ? basename : theme.prefix.section('/', -2, -2);
    const auto index = members.value(key).data;
    if (!identifier(theme.id) || index.isEmpty() || index.size() > 128 * 1024
        || index.contains('\0') || index.contains("[$") || !index.isValidUtf8()) return false;

    auto device = std::make_shared<QBuffer>();
    device->setData(index);
    device->open(QIODevice::ReadOnly);
    const KConfig config(device);
    const auto group = config.group("Sound Theme");
    theme.name = group.readEntry("Name", QString()).trimmed();
    if (theme.name.isEmpty() || theme.name.size() > 256 || group.readEntry("Hidden", false)) return false;
    const auto dirs = group.readEntry("Directories", QString()).split(',', Qt::SkipEmptyParts);
    if (dirs.isEmpty() || dirs.size() > 64) return false;
    for (const auto &dir : dirs)
        if (dir != ".") {
            if (!safePath(dir)) return false;
            for (const auto &part : dir.split('/'))
                if (!identifier(part)) return false;
        }
    for (const auto &parent : group.readEntry("Inherits", QString()).split(',', Qt::SkipEmptyParts))
        if (!identifier(parent) || parent == theme.id) return false;
    const auto sample = group.readEntry("Example", QString());
    if (!sample.isEmpty() && !identifier(sample)) return false;
    // Publish canonical lookup fields. Preserve localized names/comments from the identity group.
    QByteArray metadata("[Sound Theme]\n");
    bool identity = false, named = false;
    static const QRegularExpression label(QStringLiteral("\\A(?:Name|Comment)(?:\\[[A-Za-z0-9_@.\\-]+\\])?\\z"));
    for (const auto &raw : index.split('\n')) {
        const auto line = raw.trimmed();
        if (line.startsWith('[')) {
            identity = line == "[Sound Theme]";
        } else if (identity && line.contains('=')) {
            const auto field = line.left(line.indexOf('='));
            if (label.match(QString::fromLatin1(field)).hasMatch()) {
                metadata += line + '\n';
                named |= field == "Name";
            }
        }
    }
    if (!named) return false;
    metadata += "Directories=" + dirs.join(',').toUtf8() + '\n';
    const auto parents = group.readEntry("Inherits", QString());
    if (!parents.isEmpty()) metadata += "Inherits=" + parents.toUtf8() + '\n';
    if (!sample.isEmpty()) metadata += "Example=" + sample.toUtf8() + '\n';
    for (const auto &dir : dirs) {
        metadata += "\n[" + dir.toUtf8() + "]\n";
        for (const auto field : {"Context", "OutputProfile"}) {
            const auto value = config.group(dir).readEntry(field, QString());
            if (identifier(value)) metadata += QByteArray(field) + '=' + value.toUtf8() + '\n';
        }
    }
    theme.files.insert("index.theme", metadata);
    bool usable = false;
    qint64 total = metadata.size();
    for (auto it = members.lowerBound(theme.prefix); it != members.end() && it.key().startsWith(theme.prefix); ++it) {
        const auto rel = it.key().sliced(theme.prefix.size());
        const auto name = QFileInfo(rel).fileName();
        const auto suffix = QFileInfo(name).suffix();
        const bool sound = suffix == "wav" || suffix == "ogg" || suffix == "oga" || suffix == "disabled";
        const bool inProfile = std::any_of(dirs.cbegin(), dirs.cend(), [&](const auto &dir) {
            return dir == "." || rel.startsWith(dir + '/');
        });
        const auto upper = name.toUpper();
        const auto stem = upper.section('.', 0, 0);
        const bool documentation = stem == "COPYING" || stem == "LICENSE" || stem == "README";
        const bool notice = suffix == "license" || (documentation && (suffix.isEmpty() || suffix == "md" || suffix == "txt"))
            || (rel.startsWith("LICENSES/") && suffix == "txt");
        if (!(inProfile && (sound || suffix == "sound")) && !notice) continue;
        auto source = it;
        int depth = 0;
        while (!source->target.isEmpty()) {
            if (++depth > 32 || !source->target.startsWith(theme.prefix)) return false;
            source = members.constFind(source->target);
            if (source == members.cend()) return false;
        }
        total += source->data.size();
        if (total > contentLimit) return false;
        theme.files.insert(rel, source->data);
        usable |= sound && (suffix == "disabled" ? source->data.isEmpty() : !source->data.isEmpty());
    }
    return usable;
}

QJsonObject publish(const Theme &theme)
{
    for (const auto &root : QStandardPaths::standardLocations(QStandardPaths::GenericDataLocation)) {
        const QFileInfo existing(root + "/sounds/" + theme.id);
        if (existing.exists() || existing.isSymLink()) return {{"error", "exists"}};
    }
    if (KConfig("kdeglobals").group("Sounds").readEntry("Theme", QStringLiteral("ocean")) == theme.id)
        return {{"error", "active"}};
    const auto base = QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation) + "/sounds";
    if (!QDir().mkpath(base)) return {{"error", "write"}};
    QTemporaryDir stage(base + "/.lumen-import-XXXXXX");
    if (!stage.isValid()) return {{"error", "write"}};
    for (auto it = theme.files.begin(); it != theme.files.end(); ++it) {
        QFile file(stage.filePath(it.key()));
        if (!QDir().mkpath(QFileInfo(file).path()) || !file.open(QIODevice::WriteOnly | QIODevice::NewOnly)
            || file.write(it.value()) != it.value().size() || !file.flush()) return {{"error", "write"}};
    }
    if (renameat2(AT_FDCWD, QFile::encodeName(stage.path()).constData(), AT_FDCWD,
                  QFile::encodeName(base + '/' + theme.id).constData(), RENAME_NOREPLACE) != 0)
        return {{"error", errno == EEXIST ? "exists" : "write"}};
    stage.setAutoRemove(false);
    return {{"installed", theme.id}};
}
}

QJsonObject importSoundPackage(const QStringList &args)
{
    const bool chosen = args.size() == 4;
    if (!chosen && args.size() != 2) return {{"error", "invalid"}};
    QByteArray bytes;
    if (const auto *failure = ThemeArchive::readPackage(args[1], bytes)) return {{"error", failure}};
    const auto token = QString::fromLatin1(QCryptographicHash::hash(bytes, QCryptographicHash::Sha256).toHex());
    if (chosen && args[2] != token) return {{"error", "changed"}};
    Members members;
    if (!readMembers(bytes, members)) return {{"error", "invalid-package"}};
    const auto basename = packageName(args[1]);
    QJsonArray choices;
    Theme single;
    int indexes = 0;
    for (auto it = members.cbegin(); it != members.cend(); ++it) {
        const auto leaf = QFileInfo(it.key()).fileName();
        if (leaf != "index.theme" && leaf != "index.desktop") continue;
        if (++indexes > 32) return {{"error", "invalid-package"}};
        if (chosen && it.key() != args[3]) continue;
        Theme theme;
        if (leaf == "index.desktop" && members.contains(it.key().chopped(7) + "theme")) continue;
        if (!readTheme(members, it.key(), basename, theme)) continue;
        if (chosen) return publish(theme);
        choices.append(QJsonObject{{"id", theme.id}, {"name", theme.name}, {"key", theme.key}});
        if (choices.size() == 1) single = std::move(theme);
    }
    if (choices.isEmpty()) return {{"error", "invalid-package"}};
    if (choices.size() == 1) return publish(single);
    return {{"themes", choices}, {"token", token}};
}
