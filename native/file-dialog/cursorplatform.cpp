// Native configuration and image codecs for Lumen's cursor settings.
#include "configsync.h"
#include <KConfig>
#include <KConfigGroup>
#include <QBuffer>
#include <QCoreApplication>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QDir>
#include <QFile>
#include <QImage>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLockFile>
#include <QPainter>
#include <QProcess>
#include <QStandardPaths>
#include <QSvgRenderer>
#include <X11/Xcursor/Xcursor.h>
#include <memory>

QJsonObject cursorPackage(const QJsonObject &);

namespace {
QJsonObject error(const char *name) { return {{"error", name}}; }

QJsonObject state(const KConfigGroup& mouse, const KConfigGroup& local) {
    return {{"theme", mouse.readEntry("cursorTheme", QStringLiteral("default"))},
            {"size", mouse.readEntry("cursorSize", 24)},
            {"ownTheme", local.hasKey("cursorTheme")},
            {"ownSize", local.hasKey("cursorSize")},
            {"themeLocked", mouse.isEntryImmutable("cursorTheme")},
            {"sizeLocked", mouse.isEntryImmutable("cursorSize")}};
}

QImage vectorImage(const QString& directory, int size) {
    if (directory.isEmpty()) return {};
    QFile meta(directory + "/metadata.json");
    if (!QFileInfo(meta).isFile() || !meta.open(QIODevice::ReadOnly) || meta.size() > 512 * 1024) return {};
    const auto frames = QJsonDocument::fromJson(meta.readAll()).array();
    if (frames.isEmpty()) return {};
    const auto frame = frames.first().toObject();
    const auto filename = frame.value("filename").toString();
    const auto nominal = frame.value("nominal_size").toDouble();
    if (filename.isEmpty() || QFileInfo(filename).fileName() != filename || !filename.endsWith(".svg") || nominal < 1) return {};
    QFile svg(directory + '/' + filename);
    if (!QFileInfo(svg).isFile() || !svg.open(QIODevice::ReadOnly) || svg.size() > 2 * 1024 * 1024) return {};
    QSvgRenderer renderer(svg.readAll());
    if (!renderer.isValid()) return {};
    QSizeF extent = renderer.defaultSize();
    extent *= size / nominal;
    if (extent.isEmpty() || extent.width() > 512 || extent.height() > 512) return {};
    QImage result(extent.toSize(), QImage::Format_ARGB32_Premultiplied);
    result.fill(Qt::transparent);
    QPainter painter(&result);
    renderer.render(&painter);
    return result;
}

QImage rasterImage(const QString& path, int size) {
    const QFileInfo info(path);
    if (!info.isFile() || info.size() > 64 * 1024 * 1024) return {};
    std::unique_ptr<XcursorImage, decltype(&XcursorImageDestroy)> frame(
        XcursorFilenameLoadImage(QFile::encodeName(path).constData(), size), XcursorImageDestroy);
    if (!frame || !frame->width || !frame->height || frame->width > 1024 || frame->height > 1024 || !frame->size) return {};
    const QImage image(reinterpret_cast<const uchar*>(frame->pixels), frame->width, frame->height,
                       frame->width * 4, QImage::Format_ARGB32_Premultiplied);
    const auto target = image.size() * (double(size) / frame->size);
    if (target.isEmpty() || target.width() > 512 || target.height() > 512) return {};
    return image.scaled(target, Qt::IgnoreAspectRatio, Qt::SmoothTransformation).copy();
}

QJsonObject run(const QJsonObject& req) {
    const auto op = req.value("op").toString();
    if (op == "package") return cursorPackage(req);
    if (op == "preview") {
        const int size = req.value("size").toInt();
        const auto shapes = req.value("shapes").toArray();
        if (size < 1 || size > 128 || shapes.size() != 3) return error("invalid");
        QJsonArray images;
        for (const auto& val : shapes) {
            auto shape = val.toObject();
            auto image = vectorImage(shape.value("svg").toString(), size);
            if (image.isNull()) image = rasterImage(shape.value("raster").toString(), size);
            QByteArray png;
            QBuffer buffer(&png);
            if (!image.isNull() && buffer.open(QIODevice::WriteOnly)) image.save(&buffer, "PNG");
            images.append(QString::fromLatin1(png.toBase64()));
        }
        return {{"images", images}};
    }
    KConfig config(QStringLiteral("kcminputrc"), KConfig::NoGlobals);
    auto mouse = config.group(QStringLiteral("Mouse"));
    KConfig userConfig(QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation) + "/kcminputrc", KConfig::SimpleConfig);
    auto local = userConfig.group(QStringLiteral("Mouse"));
    if (op == "read")
        return {{"state", state(mouse, local)}, {"path", QString::fromLocal8Bit(XcursorLibraryPath())}};
    if (op != "apply") return error("invalid");
    QLockFile lock(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-cursors.lock");
    if (!lock.tryLock(0)) return error("busy");
    config.reparseConfiguration();
    userConfig.reparseConfiguration();
    const auto before = state(mouse, local);
    if (req.value("before").toObject() != before) return error("changed");
    const auto theme = req.value("theme").toString();
    const int size = req.value("size").toInt(-1);
    const bool inheritTheme = req.value("inheritTheme").toBool();
    const bool inheritSize = req.value("inheritSize").toBool();
    const bool changeTheme = inheritTheme ? before.value("ownTheme").toBool() : theme != before.value("theme").toString();
    const bool changeSize = inheritSize ? before.value("ownSize").toBool() : size != before.value("size").toInt();
    if (theme.isEmpty() || theme.contains('/') || (changeSize && !inheritSize && (size < 0 || size > 512))) return error("invalid");
    if ((changeTheme && mouse.isEntryImmutable("cursorTheme")) || (changeSize && mouse.isEntryImmutable("cursorSize"))) return error("locked");
    if (!changeTheme && !changeSize) return {{"state", before}, {"notified", true}};
    if (!config.isConfigWritable(false) || !userConfig.isConfigWritable(false)) return error("write");
    // Delete only the local entry on undo so future system defaults still apply.
    if (changeTheme) {
        if (inheritTheme) local.deleteEntry("cursorTheme", KConfig::Notify);
        else local.writeEntry("cursorTheme", theme, KConfig::Notify);
    }
    if (changeSize) {
        if (inheritSize) local.deleteEntry("cursorSize", KConfig::Notify);
        else local.writeEntry("cursorSize", size, KConfig::Notify);
    }
    if (!syncConfigNow(userConfig)) return error("write");
    config.reparseConfiguration();
    userConfig.reparseConfiguration();
    const auto updated = state(mouse, local);
    if ((inheritTheme ? updated.value("ownTheme").toBool() : updated.value("theme") != theme) ||
        (inheritSize ? updated.value("ownSize").toBool() : updated.value("size") != size)) return error("changed");
    auto message = QDBusMessage::createSignal("/KGlobalSettings", "org.kde.KGlobalSettings", "notifyChange");
    message << 5 << 0; // CursorChanged
    bool notified = QDBusConnection::sessionBus().send(message);
    if (!qEnvironmentVariableIsEmpty("DISPLAY"))
        notified = QProcess::startDetached(QStringLiteral(LUMEN_SETUP_XWAYLAND), QStringList{}) && notified;
    return {{"state", updated}, {"notified", notified}};
}
}

int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    QFile input;
    if (!input.open(stdin, QIODevice::ReadOnly)) return 1;
    const auto data = input.read(65537);
    const auto answer = data.size() > 65536 ? error("invalid") : run(QJsonDocument::fromJson(data).object());
    const auto output = QJsonDocument(answer).toJson(QJsonDocument::Compact);
    return std::fwrite(output.constData(), 1, output.size(), stdout) == size_t(output.size()) ? 0 : 1;
}
