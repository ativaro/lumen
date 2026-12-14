// Query installed KWin decorations and commit only the preferences the user edited.
#include "configsync.h"
#include "windowframes.h"
#include <KConfig>
#include <KConfigGroup>
#include <KDecoration3/DecorationThemeProvider>
#include <KPluginFactory>
#include <KPluginMetaData>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QStandardPaths>
#include <QXmlStreamReader>
#include <algorithm>
#include <memory>

namespace {
QJsonObject styleId(const QString &library, const QString &theme)
{
    return {{"library", library}, {"theme", theme}};
}

QJsonArray catalog()
{
    QJsonArray rows;
    const auto plugins = KPluginMetaData::findPlugins(QStringLiteral("org.kde.kdecoration3"));
    for (const auto &plugin : plugins) {
        const auto meta = plugin.rawData()["org.kde.kdecoration3"].toObject();
        if (meta["themes"].toVariant().toBool()) {
            std::unique_ptr<KDecoration3::DecorationThemeProvider> engine(
                KPluginFactory::instantiatePlugin<KDecoration3::DecorationThemeProvider>(plugin).plugin);
            if (engine) {
                const auto themes = engine->themes();
                for (const auto &item : themes)
                    rows.append(QJsonObject{{"id", styleId(item.pluginId(), item.themeName())}, {"name", item.visibleName()}});
            }
        } else {
            const auto name = plugin.name().isEmpty() ? plugin.pluginId() : plugin.name();
            rows.append(QJsonObject{{"id", styleId(plugin.pluginId(), name)}, {"name", name}});
        }
    }
    return rows;
}

QMap<QString, QString> schemaDefaults()
{
    QMap<QString, QString> result;
    QFile file(QStandardPaths::locate(QStandardPaths::GenericDataLocation, "config.kcfg/kwindecorationsettings.kcfg"));
    if (!file.open(QIODevice::ReadOnly))
        return result;
    QXmlStreamReader xml(&file);
    QString key;
    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement() && xml.name() == u"entry")
            key = xml.attributes().value(u"key").toString();
        else if (xml.isStartElement() && xml.name() == u"default")
            result.insert(key, xml.readElementText());
    }
    return result;
}

const QMap<QString, QStringList> keys = {
    {"style", {"library", "theme"}}, {"border", {"BorderSizeAuto", "BorderSize"}},
    {"buttons", {"ButtonsOnLeft", "ButtonsOnRight"}}, {"tips", {"ShowToolTips"}},
    {"closeOnMenu", {"CloseOnDoubleClickOnMenu"}}
};

QJsonObject snapshot(const KConfigGroup &g, const QMap<QString, QString> &defaults)
{
    const auto read = [&](const QString &key, const QString &fallback) { return g.readEntry(key, defaults.value(key, fallback)); };
    QJsonObject values{
        {"style", styleId(read("library", "org.kde.breeze"), read("theme", "Breeze"))},
        {"border", g.readEntry("BorderSizeAuto", true) ? QStringLiteral("Auto") : read("BorderSize", "Normal")},
        {"buttons", QJsonArray{read("ButtonsOnLeft", "MS"), read("ButtonsOnRight", "HIAX")}},
        {"tips", g.readEntry("ShowToolTips", true)}, {"closeOnMenu", g.readEntry("CloseOnDoubleClickOnMenu", false)}
    };
    QJsonArray locked;
    for (auto it = keys.cbegin(); it != keys.cend(); ++it) {
        if (g.config()->isImmutable() || g.isImmutable() || std::any_of(it.value().cbegin(), it.value().cend(),
            [&](const QString &key) { return g.isEntryImmutable(key); }))
            locked.append(it.key());
    }
    return {{"values", values}, {"locked", locked}, {"captureButton", defaults.contains("AlwaysShowExcludeFromCapture")}};
}
}

QJsonObject windowFrames(const QStringList &args)
{
    KConfig config(QStringLiteral("kwinrc"), KConfig::NoGlobals);
    auto group = config.group("org.kde.kdecoration2");
    const auto defaults = schemaDefaults();
    auto reply = snapshot(group, defaults);
    const auto themes = catalog();
    reply["themes"] = themes;
    if (args == QStringList{"--frames"})
        return reply;
    if (args.size() != 2 || args[0] != "--set-frames")
        return {{"error", "invalid"}};
    const auto request = QJsonDocument::fromJson(args[1].toUtf8()).object();
    const auto patch = request["changes"].toObject();
    const auto before = request["before"].toObject();
    const auto values = reply["values"].toObject();
    if (patch.isEmpty())
        return {{"error", "invalid"}};
    for (auto it = patch.begin(); it != patch.end(); ++it) {
        if (!keys.contains(it.key()) || it.value().type() != values[it.key()].type())
            return {{"error", "invalid"}};
        if (reply["locked"].toArray().contains(it.key()))
            return {{"error", "locked"}};
        if (before[it.key()] != values[it.key()])
            return {{"error", "changed"}};
    }
    if (patch.contains("style")) {
        const auto style = patch["style"].toObject();
        if (std::none_of(themes.begin(), themes.end(), [&](const QJsonValue &row) { return row.toObject()["id"] == style; }))
            return {{"error", "missing"}};
    }
    const auto buttons = patch["buttons"].toArray();
    if (patch.contains("buttons")) {
        if (buttons.size() != 2 || !buttons[0].isString() || !buttons[1].isString())
            return {{"error", "invalid"}};
        const auto old = values["buttons"].toArray();
        const auto previous = old[0].toString() + old[1].toString();
        const auto updated = buttons[0].toString() + buttons[1].toString();
        const auto supported = QStringLiteral("MNSHIAXFB_") + (reply["captureButton"].toBool() ? "E" : "");
        for (const QChar button : updated) {
            if (button == '_')
                continue;
            const auto limit = std::max<qsizetype>(previous.count(button), supported.contains(button) ? 1 : 0);
            if (updated.count(button) > limit)
                return {{"error", "invalid"}};
        }
    }
    if (patch.contains("style")) {
        const auto style = patch["style"].toObject();
        group.writeEntry("library", style["library"].toString());
        group.writeEntry("theme", style["theme"].toString());
    }
    if (patch.contains("buttons")) {
        group.writeEntry("ButtonsOnLeft", buttons[0].toString());
        group.writeEntry("ButtonsOnRight", buttons[1].toString());
    }
    if (patch.contains("border")) {
        const auto border = patch["border"].toString();
        group.writeEntry("BorderSizeAuto", border == "Auto");
        if (border != "Auto")
            group.writeEntry("BorderSize", border);
    }
    if (patch.contains("tips"))
        group.writeEntry("ShowToolTips", patch["tips"].toBool());
    if (patch.contains("closeOnMenu"))
        group.writeEntry("CloseOnDoubleClickOnMenu", patch["closeOnMenu"].toBool());
    if (!syncConfigNow(config))
        return {{"error", "write"}};
    config.reparseConfiguration();
    reply = snapshot(group, defaults);
    for (auto it = patch.begin(); it != patch.end(); ++it)
        if (reply["values"].toObject()[it.key()] != it.value())
            return {{"error", "write"}};
    reply["themes"] = themes;
    const auto call = QDBusMessage::createMethodCall("org.kde.KWin", "/KWin", "org.kde.KWin", "reconfigure");
    reply["notified"] = QDBusConnection::sessionBus().call(call, QDBus::Block, 900).type() == QDBusMessage::ReplyMessage;
    return reply;
}
