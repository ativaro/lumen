// KConfig handles escaping, inherited policy and atomic writes for the compositor's rulebook.
#include "configsync.h"
#include "windowrules.h"
#include <KConfig>
#include <KConfigGroup>
#include <QCryptographicHash>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QProcess>
#include <QSet>
#include <QStandardPaths>
#include <QUuid>
#include <QVersionNumber>
#include <algorithm>

namespace {
const QSet<QString> fields{"Description", "description", "Enabled", "types", "wmclass",
    "wmclassmatch", "wmclasscomplete", "maximizevert", "maximizevertrule", "maximizehoriz",
    "maximizehorizrule", "above", "aboverule", "title", "titlematch", "size", "sizerule"};

QVersionNumber compositorVersion()
{
    QString binary;
#ifdef LUMEN_KWIN
    binary = QStringLiteral(LUMEN_KWIN);
#endif
    if (!QFileInfo(binary).isExecutable()) {
        const QStringList paths{"/usr/bin", "/usr/local/bin"};
        binary = QStandardPaths::findExecutable("kwin_wayland", paths);
        if (binary.isEmpty()) binary = QStandardPaths::findExecutable("kwin_x11", paths);
    }
    if (binary.isEmpty()) return {};
    QProcess process;
    process.start(binary, {"--version"});
    if (!process.waitForFinished(1000) || process.exitCode())
        return {};
    const auto version = QString::fromUtf8(process.readAllStandardOutput()).trimmed().section(' ', -1);
    return QVersionNumber::fromString(version);
}

QSet<QString> inheritedGroups()
{
    QSet<QString> inherited;
    auto dirs = QStandardPaths::standardLocations(QStandardPaths::GenericConfigLocation);
    dirs.removeAll(QStandardPaths::writableLocation(QStandardPaths::GenericConfigLocation));
    for (const auto &dir : dirs) {
        const auto path = dir + "/kwinrulesrc";
        if (QFileInfo::exists(path)) {
            const auto names = KConfig(path, KConfig::SimpleConfig).groupList();
            inherited.unite(QSet<QString>(names.begin(), names.end()));
        }
    }
    return inherited;
}

struct Book {
    QStringList order;
    QJsonArray rows;
    QString stamp;
    bool locked;
};

Book inspect(KConfig &config, const QVersionNumber &version)
{
    const auto general = config.group("General");
    const auto legacy = general.readEntry("rules", QStringList{});
    const bool modern = version >= QVersionNumber(6, 8);
    auto order = modern && legacy.isEmpty() ? general.readEntry("Order", QStringList{}) : legacy;
    const auto inherited = inheritedGroups();
    bool locked = version.majorVersion() != 6 || version < QVersionNumber(6, 4)
        || config.isImmutable() || general.isImmutable() || !config.isConfigWritable(false)
        || general.isEntryImmutable("Order") || general.isEntryImmutable("rules") || general.isEntryImmutable("count");
    if (!modern && order.isEmpty()) {
        const int count = general.readEntry("count", 0);
        if (count < 0 || count > 10000) locked = true;
        else for (int i = 1; i <= count; ++i) order.append(QString::number(i));
    }
    const auto groups = config.groupList();
    const QSet<QString> groupSet(groups.begin(), groups.end());
    QSet<QString> seen;
    for (const auto &id : std::as_const(order)) {
        if (id.isEmpty() || id == "General" || id.startsWith('$') || seen.contains(id) || !groupSet.contains(id))
            locked = true;
        seen.insert(id);
    }
    for (const auto &id : groups) {
        if (id == "General" || id.startsWith('$') || seen.contains(id)) continue;
        if (modern && legacy.isEmpty()) order.prepend(id);
        else if (modern) locked = true; // Reloading a partially migrated book would discard stray groups.
    }

    QJsonArray rows, digest;
    digest.append(QJsonArray::fromStringList(order));
    for (const auto &id : std::as_const(order)) {
        const auto group = config.group(id);
        const bool byPolicy = inherited.contains(id) || group.isImmutable()
            || std::any_of(fields.cbegin(), fields.cend(), [&](const QString &k){ return group.isEntryImmutable(k); });
        QJsonObject data, all;
        bool extra = !group.groupList().isEmpty();
        const auto entries = group.entryMap();
        for (auto it = entries.begin(); it != entries.end(); ++it) {
            all.insert(it.key(),it.value());
            if (fields.contains(it.key())) data.insert(it.key(), it.value());
            else extra = true;
        }
        digest.append(QJsonArray{id, all, extra, byPolicy});
        rows.append(QJsonObject{{"id", id}, {"fields", data}, {"extra", extra}, {"locked", byPolicy}});
    }
    digest.append(locked);
    const auto hash = QCryptographicHash::hash(QJsonDocument(digest).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256);
    return {order, rows, QString::fromLatin1(hash.toHex()), locked};
}
QJsonObject view(const Book &book)
{
    return {{"rows", book.rows}, {"stamp", book.stamp}, {"locked", book.locked}};
}
}

QJsonObject windowRules(const QStringList &args)
{
    const auto version = compositorVersion();
    if (version.isNull()) return {{"error", "unavailable"}};
    KConfig config(QStringLiteral("kwinrulesrc"), KConfig::NoGlobals);
    auto book = inspect(config, version);
    if (args == QStringList{"--rulebook"}) return view(book);
    if (args.size() != 2 || args[0] != "--write-rulebook") return {{"error", "invalid"}};
    const auto patch = QJsonDocument::fromJson(args[1].toUtf8()).object();
    if (book.locked) return {{"error", "locked"}};
    if (patch["stamp"] != book.stamp) return {{"error", "changed"}};
    const auto op = patch["op"].toString();
    const bool moving = op == "earlier" || op == "later";
    QString id = patch["id"].toString();
    if (op == "add") {
        do { id = QUuid::createUuid().toString(QUuid::WithoutBraces); } while (config.hasGroup(id));
    } else {
        if (!book.order.contains(id)) return {{"error", "changed"}};
        const auto row = book.rows[book.order.indexOf(id)].toObject();
        if (row["locked"].toBool() || (!moving && row["extra"].toBool())) return {{"error", "locked"}};
        if (!moving && op != "update" && op != "remove") return {{"error", "invalid"}};
    }
    auto group = config.group(id);
    if (moving) {
        const auto index = book.order.indexOf(id);
        const auto target = index + (op == "earlier" ? -1 : 1);
        if (target < 0 || target >= book.rows.size()) return {{"error", "changed"}};
        if (book.rows[target].toObject()["locked"].toBool()) return {{"error", "locked"}};
        book.order.swapItemsAt(index, target);
    } else if (op == "remove") {
        group.deleteGroup();
        book.order.removeAll(id);
    } else {
        const auto set = patch["set"].toObject();
        if (set.isEmpty()) return {{"error", "invalid"}};
        for (auto it = set.begin(); it != set.end(); ++it) {
            if (!fields.contains(it.key()) || !it.value().isString() || group.isEntryImmutable(it.key()))
                return {{"error", "locked"}};
        }
        for (auto it = set.begin(); it != set.end(); ++it)
            group.writeEntry(it.key(), it.value().toString());
        if (op == "add") book.order.append(id);
    }
    if (op != "update") {
        auto general = config.group("General");
        if (version >= QVersionNumber(6, 8)) {
            general.writeEntry("Order", book.order);
            if (general.hasKey("rules")) general.deleteEntry("rules");
            if (general.hasKey("count")) general.deleteEntry("count");
        } else {
            general.writeEntry("rules", book.order);
            general.writeEntry("count", book.order.size());
        }
    }
    if (!syncConfigNow(config)) return {{"error", "write"}};
    const auto call = QDBusMessage::createMethodCall("org.kde.KWin", "/KWin", "org.kde.KWin", "reconfigure");
    const bool notified = QDBusConnection::sessionBus().call(call, QDBus::Block, 1000).type() == QDBusMessage::ReplyMessage;
    config.reparseConfiguration();
    auto response = view(inspect(config, version));
    response["notified"] = notified;
    response["id"] = id;
    return response;
}
