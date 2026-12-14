// KConfig storage for lumen-proxy. All settings in one edit are synced together.
#include "configsync.h"
#include <KConfig>
#include <KConfigGroup>
#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLockFile>
#include <QStandardPaths>
#include <cstdio>

namespace {
const QStringList fields { "ProxyType", "httpProxy", "httpsProxy", "ftpProxy", "socksProxy", "NoProxyFor",
    "ReversedException", "Proxy Config Script", "LumenInactiveProxy" };
QJsonObject problem(const QString& key) { return { { "error", key } }; }
QJsonObject snapshot(const KConfigGroup& group) {
    QJsonObject values;
    QJsonArray locked;
    for (const auto& field : fields) {
        values[field] = group.readEntry(field, QString());
        if (group.isEntryImmutable(field))
            locked.append(field);
    }
    QJsonObject state { { "values", values }, { "locked", locked } };
    state["revision"] = QString::fromLatin1(
        QCryptographicHash::hash(QJsonDocument(state).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256)
            .toHex());
    return state;
}
QJsonObject run(const QJsonObject& request) {
    KConfig file(QStringLiteral("kioslaverc"), KConfig::NoGlobals);
    auto group = file.group(QStringLiteral("Proxy Settings"));
    if (request.value("op") == "read")
        return snapshot(group);
    if (request.value("op") != "write" || !request.value("patch").isObject())
        return problem("invalid");
    QLockFile lock(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-proxy.lock");
    if (!lock.tryLock(0))
        return problem("busy");
    file.reparseConfiguration();
    const auto previous = snapshot(group);
    if (request.value("revision") != previous.value("revision"))
        return problem("changed");
    const auto patch = request.value("patch").toObject();
    for (auto it = patch.begin(); it != patch.end(); ++it) {
        if (!fields.contains(it.key()) || !it.value().isString())
            return problem("invalid");
        if (group.isEntryImmutable(it.key()))
            return problem("locked");
    }
    for (auto it = patch.begin(); it != patch.end(); ++it)
        group.writeEntry(it.key(), it.value().toString());
    if (!syncConfigNow(file))
        return problem("write");
    file.reparseConfiguration();
    auto result = snapshot(group);
    for (auto it = patch.begin(); it != patch.end(); ++it)
        if (result.value("values").toObject().value(it.key()) != it.value())
            return problem("changed");
    auto signal
        = QDBusMessage::createSignal("/KIO/Scheduler", "org.kde.KIO.Scheduler", "reparseSlaveConfiguration");
    signal << QString();
    result["notified"] = QDBusConnection::sessionBus().send(signal);
    return result;
}
}
int main(int argc, char** argv) {
    QCoreApplication app(argc, argv);
    QFile input;
    if (!input.open(stdin, QIODevice::ReadOnly))
        return 1;
    const auto bytes = input.read(1024 * 1024 + 1);
    const auto reply
        = bytes.size() > 1024 * 1024 ? problem("invalid") : run(QJsonDocument::fromJson(bytes).object());
    const auto output = QJsonDocument(reply).toJson(QJsonDocument::Compact);
    return std::fwrite(output.constData(), 1, output.size(), stdout) == size_t(output.size()) ? 0 : 1;
}
