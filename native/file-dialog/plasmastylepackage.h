// Expand one Plasma 6 style into the caller's private staging directory.
#pragma once
#include "themearchive.h"
#include <QJsonDocument>
#include <QJsonObject>
#include <QSet>

inline QJsonObject unpackStyle(const QString &archive, const QString &destination)
{
    using namespace ThemeArchive;
    const QJsonObject invalid{{"error", "invalid-package"}};
    QByteArray bytes;
    if (const char *error = readPackage(archive, bytes)) return {{"error", error}};
    Members members;
    if (!readMembers(bytes, members)) return invalid;

    QString prefix, id;
    bool declaredStyle = false;
    for (auto it = members.cbegin(); it != members.cend(); ++it) {
        const auto parts = it.key().split('/');
        if (parts.size() > 2 || parts.last() != "metadata.json") continue;
        const auto meta = QJsonDocument::fromJson(it->data).object();
        const auto plugin = meta.value("KPlugin").toObject();
        const auto candidate = plugin.value("Id").toString();
        if (!identifier(candidate) || plugin.value("Name").toString().trimmed().isEmpty()) continue;
        if (meta.value("KPackageStructure").toString("Plasma/Theme") != "Plasma/Theme" || !id.isEmpty())
            return invalid;
        prefix = it.key().chopped(QStringLiteral("metadata.json").size());
        id = candidate;
        declaredStyle = meta.value("KPackageStructure").toString() == "Plasma/Theme" || meta.contains("X-Plasma-API");
    }
    if (id.isEmpty()) return invalid;
    const QDir stage(destination);
    if (!stage.exists() || !stage.isEmpty()) return {{"error", "write"}};
    int total = 0;
    bool hasStyle = declaredStyle;
    const QSet<QString> artwork{"widgets", "dialogs", "icons", "opaque", "translucent", "solid",
                                "wallpapers", "weather", "locolor", "animations"};
    for (auto it = members.cbegin(); it != members.cend(); ++it) {
        if (!it.key().startsWith(prefix)) continue;
        const auto path = it.key().mid(prefix.size());
        const bool config = path == "plasmarc" || path == "colors";
        const auto top = path.section('/', 0, 0);
        const auto ext = QFileInfo(path).suffix().toLower();
        const bool graphic = path.contains('/') && artwork.contains(top) &&
            (ext == "svg" || ext == "svgz" || ext == "png" || ext == "jpg" || ext == "jpeg" || ext == "webp"
             || (top == "wallpapers" && ext == "json"));
        // Keep the package's credits and licence alongside its artwork.
        const auto base = path.section('.', 0, 0).toUpper();
        const bool notice = !path.contains('/') && (base == "AUTHORS" || base == "LICENSE" || base == "COPYING"
                                                   || base == "README" || base == "LICENCE");
        if (!config && !graphic && !notice && top != "LICENSES" && path != "metadata.json") continue;
        auto source = it;
        QSet<QString> chain;
        while (!source->target.isEmpty()) {
            if (!source->target.startsWith(prefix) || chain.contains(source.key())) return invalid;
            chain.insert(source.key());
            source = members.constFind(source->target);
            if (source == members.cend() || chain.size() > 32) return invalid;
        }
        if (config && source->data.contains("[$e]")) return invalid;
        total += source->data.size();
        if (total > contentLimit) return invalid;
        const auto target = stage.filePath(path);
        if (!QDir().mkpath(QFileInfo(target).path())) return {{"error", "write"}};
        QFile file(target);
        if (!file.open(QIODevice::WriteOnly | QIODevice::NewOnly) || file.write(source->data) != source->data.size()
            || !file.flush()) return {{"error", "write"}};
        hasStyle |= config || graphic;
    }
    return hasStyle ? QJsonObject{{"id", id}} : invalid;
}
