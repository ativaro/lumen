// SPDX-License-Identifier: GPL-3.0-only
#include "configsync.h"
#include "windowplacements.h"

#include <KConfig>
#include <KConfigGroup>
#include <KPluginMetaData>
#include <QCryptographicHash>
#include <QDBusConnection>
#include <QDBusConnectionInterface>
#include <QDBusMessage>
#include <QDBusVirtualObject>
#include <QEventLoop>
#include <QElapsedTimer>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QScopeGuard>
#include <QStandardPaths>
#include <QTemporaryFile>
#include <QThread>
#include <QTimer>
#include <optional>

namespace {
const QString plugin = QStringLiteral("lumen-window-placement");
const QString service = QStringLiteral("org.kde.KWin");
const QString scripting = QStringLiteral("org.kde.kwin.Scripting");
const QString api = QStringLiteral("org.lumen.WindowPlacement");
constexpr int deadline = 800;
const auto error = [](const char *code) { return QJsonObject{{"error", code}}; };

QDBusMessage invoke(const QDBusConnection &bus, const QString &destination, const QString &path,
                    const QString &interface, const QString &method, const QVariantList &args = {})
{
    auto call = QDBusMessage::createMethodCall(destination, path, interface, method);
    call.setArguments(args);
    return bus.call(call, QDBus::Block, deadline);
}

class Inventory final : public QDBusVirtualObject {
public:
    explicit Inventory(QString compositor) : owner(std::move(compositor)) {}
    QString introspect(const QString &) const override { return {}; }
    bool handleMessage(const QDBusMessage &message, const QDBusConnection &bus) override {
        if (message.service() != owner || message.interface() != api || message.member() != "Inventory"
            || message.signature() != "s" || outputs.has_value()) return false;
        const auto data = message.arguments().first().toString().toUtf8();
        if (data.size() <= 65536) {
            const auto doc = QJsonDocument::fromJson(data);
            if (doc.isArray() && doc.array().size() <= 128) outputs = doc.array();
        }
        bus.send(message.createReply());
        loop.quit();
        return true;
    }
    QEventLoop loop;
    std::optional<QJsonArray> outputs;
private:
    QString owner;
};

// wl_output omits serial numbers. Ask the same KWin objects used by the placement script.
std::optional<QJsonArray> inventory(QDBusConnection bus, const QString &owner)
{
    Inventory receiver(owner);
    if (!bus.registerVirtualObject("/Outputs", &receiver)) return {};
    const auto unbind = qScopeGuard([&] { bus.unregisterObject("/Outputs"); });
    QFile source(QStringLiteral(":/lumen/outputs.js"));
    QTemporaryFile program(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation)
                           + "/lumen-window-outputs-XXXXXX.js");
    if (!source.open(QIODevice::ReadOnly) || !program.open()) return {};
    const auto name = QFileInfo(program.fileName()).completeBaseName();
    const auto binding = QJsonDocument(QJsonArray{bus.baseService(), name}).toJson(QJsonDocument::Compact);
    const QByteArray code = "const lumenQuery = " + binding + ";\n" + source.readAll();
    if (program.write(code) != code.size() || !program.flush()) return {};
    program.close();
    const auto id = invoke(bus, owner, "/Scripting", scripting, "loadScript", {program.fileName(), name});
    if (id.type() != QDBusMessage::ReplyMessage || id.signature() != "i" || id.arguments()[0].toInt() < 0) return {};
    const auto unload = qScopeGuard([&] { invoke(bus, owner, "/Scripting", scripting, "unloadScript", {name}); });
    const auto run = invoke(bus, owner, "/Scripting/Script" + id.arguments()[0].toString(), "org.kde.kwin.Script", "run");
    if (run.type() != QDBusMessage::ReplyMessage) return {};
    if (!receiver.outputs.has_value()) {
        QTimer::singleShot(deadline, &receiver.loop, &QEventLoop::quit);
        receiver.loop.exec();
    }
    return receiver.outputs;
}

QJsonObject configuration(KConfig &config)
{
    auto group = config.group("Script-lumen-window-placement");
    auto plugins = config.group("Plugins");
    const QString raw = group.readEntry("Placements", QStringLiteral("[]"));
    const auto data = raw.size() <= 65536 ? QJsonDocument::fromJson(raw.toUtf8()) : QJsonDocument{};
    const QString dir = QStandardPaths::locate(QStandardPaths::GenericDataLocation,
        "kwin/scripts/" + plugin, QStandardPaths::LocateDirectory);
    const auto metadata = dir.isEmpty() ? KPluginMetaData{} : KPluginMetaData::fromJsonFile(dir + "/metadata.json");
    const bool installed = metadata.isValid() && metadata.pluginId() == plugin
        && metadata.value("X-Plasma-API") == "javascript"
        && QFileInfo(dir + "/contents/code/main.js").isReadable();
    const bool enabled = metadata.isEnabled(plugins);
    const bool locked = config.isImmutable() || group.isImmutable() || group.isEntryImmutable("Placements")
        || !config.isConfigWritable(false) || !data.isArray() || data.array().size() > 128;
    const QJsonArray identity{raw, installed, enabled, locked};
    const auto hash = QCryptographicHash::hash(QJsonDocument(identity).toJson(QJsonDocument::Compact),
                                               QCryptographicHash::Sha256).toHex();
    return {{"rows", data.isArray() ? data.array() : QJsonArray{}}, {"stamp", QString::fromLatin1(hash)},
            {"locked", locked}, {"status", !installed ? "missing" : !enabled ? "disabled" : "ready"}};
}

bool loaded(const QDBusConnection &bus, const QString &owner)
{
    const auto result = invoke(bus, owner, "/Scripting", scripting, "isScriptLoaded", {plugin});
    return result.type() == QDBusMessage::ReplyMessage && result.signature() == "b"
        && result.arguments()[0].toBool();
}
}

QJsonObject windowPlacements(const QStringList &args)
{
    KConfig config(QStringLiteral("kwinrc"), KConfig::NoGlobals);
    auto view = configuration(config);
    if (args == QStringList{"--placements"}) {
        view["outputs"] = QJsonArray{};
        view["active"] = false;
        if (view["status"] != "ready") return view;
        auto bus = QDBusConnection::sessionBus();
        const auto owner = bus.interface() ? bus.interface()->serviceOwner(service).value() : QString{};
        const auto available = owner.isEmpty() ? std::nullopt : inventory(bus, owner);
        if (available.has_value()) {
            view["outputs"] = *available;
            view["active"] = loaded(bus, owner);
        } else view["status"] = "unavailable";
        return view;
    }
    if (args.size() != 2 || args[0] != "--write-placements") return error("invalid");
    const auto patch = QJsonDocument::fromJson(args[1].toUtf8()).object();
    if (patch["stamp"] != view["stamp"]) return error("changed");
    if (view["locked"].toBool() || view["status"] != "ready") return error("locked");
    const auto rows = patch["rows"];
    const auto raw = QJsonDocument(rows.toArray()).toJson(QJsonDocument::Compact);
    if (!rows.isArray() || rows.toArray().size() > 128 || raw.size() > 65536) return error("invalid");
    auto group = config.group("Script-lumen-window-placement");
    group.writeEntry("Placements", QString::fromUtf8(raw));
    if (!syncConfigNow(config)) return error("write");
    config.reparseConfiguration();
    view = configuration(config);
    if (view["rows"] != rows) return error("changed");
    auto bus = QDBusConnection::sessionBus();
    const QString owner = bus.interface() ? bus.interface()->serviceOwner(service).value() : QString{};
    bool active = false;
    // Reconfiguration is scheduled. Allow a just-installed plugin to finish its first load.
    if (!owner.isEmpty() && view["status"] == "ready"
        && invoke(bus, owner, "/KWin", service, "reconfigure").type() == QDBusMessage::ReplyMessage) {
        QElapsedTimer timer;
        timer.start();
        while (!(active = loaded(bus, owner)) && timer.elapsed() < deadline)
            QThread::msleep(30);
    }
    view["notified"] = active;
    view["active"] = active;
    return view;
}
