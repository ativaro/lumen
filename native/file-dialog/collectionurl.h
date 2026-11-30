#pragma once
#include <QUrl>
#include <algorithm>

inline bool validCollectionPath(const QUrl &url) {
    if (!url.isValid() || !url.authority().isEmpty() || url.hasQuery() || url.hasFragment()) return false;
    const auto path = url.path(QUrl::FullyEncoded);
    if ((!path.isEmpty() && !path.startsWith('/') && url.scheme() != "desktop") || path.contains("//")) return false;
    for (const auto &part : path.split('/')) {
        const auto bytes = QByteArray::fromPercentEncoding(part.toUtf8());
        if (!bytes.isValidUtf8() || bytes == "." || bytes == ".." || bytes.contains('/') || bytes.contains('\0'))
            return false;
    }
    return true;
}

inline bool isTrashUrl(const QUrl &url) {
    if (url.scheme() != "trash" || !validCollectionPath(url)) return false;
    const auto parts = url.path(QUrl::FullyDecoded).split('/', Qt::SkipEmptyParts);
    if (parts.isEmpty()) return true;
    const auto &top = parts.front();
    const auto dash = top.indexOf('-');
    if (dash < 1) return false;
    const auto name = top.mid(dash + 1);
    const auto volume = top.left(dash);
    bool validVolume = false;
    volume.toULongLong(&validVolume);
    return validVolume && !name.isEmpty() && name != "." && name != ".." && volume.size() <= 20 &&
           std::all_of(volume.begin(), volume.end(), [](QChar ch) { return ch >= u'0' && ch <= u'9'; });
}
