// Import GTK artwork into the Rust library's private staging directory.
#include "gtkstyle.h"
#include "themearchive.h"
#include <QCryptographicHash>
#include <QJsonArray>
#include <QStandardPaths>

namespace
{
using namespace ThemeArchive;
const QRegularExpression gtk3(QStringLiteral(R"(\Agtk-3\.(?:[02468]|1[02468]|2[024])\z)"));

bool dataFile(const QString &path)
{
    static const QSet<QString> extensions{"css",  "png",  "svg", "svgz",     "jpg",
                                          "jpeg", "webp", "xpm", "gresource"};
    return extensions.contains(QFileInfo(path).suffix().toLower());
}

bool writeStyle(const Members &members, const QString &prefix, const QDir &stage)
{
    struct Tree {
        QString source, dest;
    };
    QList<Tree> pending{{prefix, {}}};
    QSet<QString> directories, files;
    qint64 total = 0;
    bool stylesheet = false;
    while (!pending.isEmpty()) {
        const auto tree = pending.takeLast();
        if (directories.contains(tree.dest) || tree.dest.size() > 768 || directories.size() >= 4096)
            return false;
        directories.insert(tree.dest);
        for (auto it = members.lowerBound(tree.source);
             it != members.cend() && it.key().startsWith(tree.source); ++it) {
            const auto path = tree.dest + it.key().sliced(tree.source.size());
            const auto top = path.section('/', 0, 0);
            // Corresponding components for a shell or window manager belong to another settings page.
            if (top.startsWith('.') || top == "gtk-2.0" || top == "gnome-shell" || top == "cinnamon" ||
                top == "xfwm4" || top == "metacity-1" || top == "openbox-3" || top == "unity")
                continue;
            const auto real = it->target.isEmpty() ? it.key() : resolve(members, it.key());
            if (real.isEmpty())
                return false;
            const auto target = members.constFind(real);
            if (!it->target.isEmpty() && target == members.cend()) {
                const auto dir = real + '/';
                auto first = members.lowerBound(dir);
                if (first != members.cend() && first.key().startsWith(dir)) {
                    if (pending.size() >= 4096 || path.count('/') >= 32)
                        return false;
                    pending.append({dir, path + '/'});
                } else if (dataFile(path))
                    return false;
                continue;
            }
            if (!dataFile(path))
                continue;
            if (target == members.cend() || files.size() >= 16384 || files.contains(path))
                return false;
            total += target->data.size();
            if (total > contentLimit || !save(stage, path, target->data))
                return false;
            files.insert(path);
            if (gtk3.match(top).hasMatch() && path == top + "/gtk.css") {
                if (target->data.trimmed().isEmpty() || !target->data.isValidUtf8() ||
                    target->data.contains('\0'))
                    return false;
                stylesheet = true;
            }
        }
    }
    return stylesheet && saveNotices(members, prefix, stage, total);
}
} // namespace

QJsonObject unpackGtkStyle(const QStringList &args)
{
    using namespace ThemeArchive;
    const QJsonObject invalid{{"error", "invalid-package"}};
    if (args.size() != 3 && args.size() != 5)
        return invalid;
    const QFileInfo stage(args[2]);
    const auto userData = QStandardPaths::writableLocation(QStandardPaths::GenericDataLocation);
    if (!stage.isAbsolute() || !stage.isDir() || stage.isSymLink() || stage.ownerId() != getuid() ||
        !stage.fileName().startsWith(".lumen-style-") ||
        stage.dir().canonicalPath() != QFileInfo(userData).canonicalFilePath() ||
        !QDir(stage.filePath())
             .isEmpty(QDir::AllEntries | QDir::Hidden | QDir::System | QDir::NoDotAndDotDot))
        return {{"error", "write"}};
    QByteArray bytes;
    if (const auto *error = readPackage(args[1], bytes))
        return {{"error", error}};
    const auto digest =
        QString::fromLatin1(QCryptographicHash::hash(bytes, QCryptographicHash::Sha256).toHex());
    if (args.size() == 5 && args[4] != digest)
        return {{"error", "changed"}};
    Members members;
    if (!readMembers(bytes, members))
        return invalid;
    QMap<QString, QString> variants;
    for (auto it = members.cbegin(); it != members.cend(); ++it) {
        auto key = it.key();
        if (!it->target.isEmpty() && gtk3.match(key.section('/', -1)).hasMatch())
            key += "/gtk.css";
        if (key.section('/', -1) != "gtk.css" || !gtk3.match(key.section('/', -2, -2)).hasMatch() ||
            !members.contains(resolve(members, key)))
            continue;
        const auto prefix = key.left(key.size() - key.section('/', -2).size());
        const auto id = prefix.isEmpty() ? packageName(args[1]) : prefix.section('/', -2, -2);
        if (id.isEmpty() || id.startsWith('.') || id.trimmed() != id || id.contains(':') || !safePath(id))
            return invalid;
        if (variants.contains(id) && variants.value(id) != prefix)
            return invalid;
        variants.insert(id, prefix);
        if (variants.size() > 64)
            return invalid;
    }
    if (variants.isEmpty())
        return invalid;
    if (variants.size() > 1 && args.size() == 3) {
        QJsonArray choices;
        for (const auto &key : variants.keys())
            choices.append(QJsonObject{{"id", key}, {"name", key}});
        return {{"choices", choices}, {"digest", digest}};
    }
    const auto choice = args.size() == 5 ? variants.constFind(args[3]) : variants.cbegin();
    if (choice == variants.cend() || !writeStyle(members, choice.value(), QDir(args[2])))
        return invalid;
    return {{"id", choice.key()}};
}
