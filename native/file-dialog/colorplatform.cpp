// Bridge between the Lumen color picker and the Plasma session's palette settings.
#include "nightlight.h"
#include "effectsettings.h"
#include <KColorScheme>
#include <KSharedConfig>
#include <KConfig>
#include <KConfigGroup>
#include <KPluginFactory>
#include <KPluginMetaData>
#include <KQuickConfigModule>
#include <QAbstractItemModel>
#include <QApplication>
#include <QCryptographicHash>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLockFile>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QTemporaryFile>
#include <memory>

namespace {
QJsonObject error(const char* code) { return { { "error", code } }; }

QStringList sorted(QStringList names)
{
    names.sort();
    return names;
}

void entries(const KConfigGroup& group, QJsonArray& revision, bool& locked)
{
    locked |= group.isImmutable();
    for (const auto& key : sorted(group.keyList())) {
        locked |= group.isEntryImmutable(key);
        revision.append(QJsonArray { key, group.readEntry(key, QString()) });
    }
    for (const auto& name : sorted(group.groupList())) {
        QJsonArray nested;
        entries(group.group(name), nested, locked);
        revision.append(QJsonArray { name, nested });
    }
}

QJsonObject state()
{
    KConfig config(QStringLiteral("kdeglobals"));
    const KConfigGroup general = config.group("General");
    const auto accent = general.readEntry("AccentColor", QColor(Qt::transparent));
    const bool wallpaper = general.readEntry("accentColorFromWallpaper", false);
    const auto scheme = general.readEntry("ColorScheme", QStringLiteral("BreezeLight"));
    bool locked = config.isImmutable() || general.isImmutable();
    QJsonArray revision;
    for (const auto& key :
        { "ColorScheme", "ColorSchemeHash", "AccentColor", "LastUsedCustomAccentColor", "accentColorFromWallpaper" }) {
        locked |= general.isEntryImmutable(key);
        revision.append(general.readEntry(key, QString()));
    }
    for (const auto& name : sorted(config.groupList())) {
        if (name == "WM" || name.startsWith("Colors:") || name.startsWith("ColorEffects:")) {
            const auto group = config.group(name);
            QJsonArray values;
            entries(group, values, locked);
            revision.append(QJsonArray { name, values });
        }
    }
    auto kde = config.group("KDE");
    for (const auto& key : { "contrast", "frameContrast" }) {
        locked |= kde.isEntryImmutable(key);
        revision.append(kde.readEntry(key, QString()));
    }
    revision.append(locked);
    const auto stamp
        = QCryptographicHash::hash(QJsonDocument(revision).toJson(QJsonDocument::Compact), QCryptographicHash::Sha256)
              .toHex();
    return { { "scheme", scheme },
        { "mode",
            wallpaper            ? "wallpaper"
                : accent.alpha() ? "custom"
                                 : "scheme" },
        { "color", accent.alpha() ? accent.name() : QString() },
        { "last", general.readEntry("LastUsedCustomAccentColor", QColor("#3584e4")).name() },
        { "stamp", QString::fromLatin1(stamp) }, { "locked", locked } };
}

QColor wallpaperAccent()
{
    auto msg = QDBusMessage::createMethodCall("org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell", "color");
    msg.setAutoStartService(false);
    const auto reply = QDBusConnection::sessionBus().call(msg, QDBus::Block, 800);
    if (reply.type() != QDBusMessage::ReplyMessage || reply.arguments().isEmpty())
        return { };
    const auto color = QColor::fromRgba(reply.arguments().first().toUInt());
    return color.alpha() ? color : QColor();
}

QJsonObject run(const QJsonObject& req)
{
    if (req["op"] == "night-state" || req["op"] == "night-apply") return nightLightSettings(req);
    if (req["op"] == "schedule-state" || req["op"] == "schedule-apply") return dayNightSettings(req);
    if (req["op"] == "effects-state" || req["op"] == "effect-apply") return effectSettings(req);
    if (req["op"] == "sample" || req["op"] == "role-sample") {
        const auto path = req["path"].toString();
        if (!QFileInfo(path).isFile())
            return error("preview");
        auto config = KSharedConfig::openConfig(path, KConfig::SimpleConfig);
        if (req["op"] == "role-sample") {
            static const QMap<QString, KColorScheme::ColorSet> sets {
                { "View", KColorScheme::View }, { "Window", KColorScheme::Window }, { "Button", KColorScheme::Button },
                { "Selection", KColorScheme::Selection }, { "Tooltip", KColorScheme::Tooltip },
                { "Complementary", KColorScheme::Complementary }, { "Header", KColorScheme::Header }
            };
            const auto set = sets.constFind(req["set"].toString());
            if (set == sets.cend())
                return error("invalid");
            const auto state = req["state"].toString();
            const KColorScheme scheme(state == "disabled" ? QPalette::Disabled : state == "inactive" ? QPalette::Inactive : QPalette::Active,
                set.value(), config);
            QJsonObject colors;
            colors.insert("BackgroundNormal", scheme.background().color().name(QColor::HexArgb));
            colors.insert("BackgroundAlternate", scheme.background(KColorScheme::AlternateBackground).color().name(QColor::HexArgb));
            const QStringList foreground { "ForegroundNormal", "ForegroundInactive", "ForegroundActive", "ForegroundLink",
                "ForegroundVisited", "ForegroundNegative", "ForegroundNeutral", "ForegroundPositive" };
            for (int i = 0; i < foreground.size(); ++i)
                colors.insert(foreground.at(i), scheme.foreground(static_cast<KColorScheme::ForegroundRole>(i)).color().name(QColor::HexArgb));
            colors.insert("DecorationFocus", scheme.decoration(KColorScheme::FocusColor).color().name(QColor::HexArgb));
            colors.insert("DecorationHover", scheme.decoration(KColorScheme::HoverColor).color().name(QColor::HexArgb));
            return { { "colors", colors } };
        }
        const auto palette = KColorScheme::createApplicationPalette(config);
        return { { "palette",
            QJsonObject { { "window", palette.window().color().name() },
                { "text", palette.windowText().color().name() }, { "selection", palette.highlight().color().name() },
                { "selectedText", palette.highlightedText().color().name() } } } };
    }
    auto before = state();
    const QColor wallpaper = wallpaperAccent();
    if (req["op"] == "state")
        return { { "state", before }, { "wallpaper", !wallpaper.isValid() ? QString() : wallpaper.name() } };
    if (req["op"] != "apply")
        return error("invalid");
    QLockFile lock(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-system-colors.lock");
    if (!lock.tryLock(0))
        return error("busy");
    before = state();
    if (before["stamp"] != req["stamp"])
        return error("changed");
    if (before["locked"].toBool())
        return error("locked");
    const QString id = req["scheme"].toString(), mode = req["mode"].toString();
    if (id.isEmpty() || id.contains('/') || id.contains(QChar::Null))
        return error("invalid");
    const auto path = QStandardPaths::locate(QStandardPaths::GenericDataLocation, "color-schemes/" + id + ".colors");
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly) || file.size() > 1024 * 1024
        || QString::fromLatin1(QCryptographicHash::hash(file.readAll(), QCryptographicHash::Sha256).toHex())
            != req["file"].toString())
        return error("changed");
    QColor accent(Qt::transparent);
    if (mode == "custom") {
        const auto color = req["color"].toString();
        if (!QRegularExpression("^#[a-fA-F0-9]{6}$").match(color).hasMatch())
            return error("invalid");
        accent = QColor(color);
    } else if (mode == "wallpaper") {
        accent = wallpaper.isValid() ? wallpaper : QColor(before["color"].toString());
        if (!wallpaper.isValid() && (before["mode"] != "wallpaper" || !accent.isValid()))
            return error("wallpaper");
        if (accent.name() != req["color"].toString())
            return error("changed");
    } else if (mode != "scheme")
        return error("invalid");

    // Use the session's own save operation for palette groups and live notifications.
    // Instantiate the configuration backend only; no KDE settings window is opened.
    const auto meta = KPluginMetaData::findPluginById("plasma/kcms/systemsettings", "kcm_colors");
    auto result = KPluginFactory::instantiatePlugin<KQuickConfigModule>(meta);
    if (!result)
        return error("unavailable");
    std::unique_ptr<KQuickConfigModule> module(result.plugin);
    QCoreApplication::processEvents(); // registers the module's KConfigXT settings
    module->load();
    auto* model = qvariant_cast<QAbstractItemModel*>(module->property("model"));
    if (!model || !model->roleNames().values().contains("schemeName"))
        return error("unavailable");
    const int role = model->roleNames().key("schemeName");
    bool installed = false;
    for (int i = 0; i < model->rowCount(); ++i)
        if (model->index(i, 0).data(role).toString() == id) {
            installed = true;
            break;
        }
    if (!installed)
        return error("missing");
    if (state()["stamp"] != before["stamp"])
        return error("changed");
    if (!model->setProperty("selectedScheme", id)
        || !module->setProperty("accentColorFromWallpaper", mode == "wallpaper")
        || !module->setProperty("accentColor", accent)
        || (mode == "custom" && !module->setProperty("lastUsedCustomAccentColor", accent)))
        return error("unavailable");
    module->save();
    const auto after = state();
    if (after["scheme"] != id || after["mode"] != mode || (mode != "scheme" && after["color"] != accent.name()))
        return error("write");
    return { { "state", after } };
}
}
int main(int argc, char** argv)
{
    const bool preview = argc == 4 && QByteArray(argv[1]) == "--role-sample";
    const QString set = preview ? QString::fromLocal8Bit(argv[2]) : QString();
    const QString state = preview ? QString::fromLocal8Bit(argv[3]) : QString();
    const bool configure = argc == 3 && QByteArray(argv[1]) == "--effect-settings";
    const QString effect = configure ? QString::fromLocal8Bit(argv[2]) : QString();
    int qtArgc = 1;
    QApplication app(qtArgc, argv);
    if (configure) return configureEffect(effect);
    QFile input;
    if (!input.open(stdin, QIODevice::ReadOnly))
        return 1;
    QJsonObject reply;
    if (preview) {
        QTemporaryFile file(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-preview-XXXXXX.colors");
        const auto content = input.read(1024 * 1024 + 1);
        if (content.size() > 1024 * 1024 || !file.open() || file.write(content) != content.size() || !file.flush())
            reply = error("preview");
        else
            reply = run({ { "op", "role-sample" }, { "path", file.fileName() }, { "set", set }, { "state", state } });
    } else {
        const auto request = input.read(16385);
        reply = request.size() > 16384 ? error("invalid") : run(QJsonDocument::fromJson(request).object());
    }
    const auto bytes = QJsonDocument(reply).toJson(QJsonDocument::Compact);
    return std::fwrite(bytes.constData(), 1, bytes.size(), stdout) == size_t(bytes.size()) ? 0 : 1;
}
