// The platform boundary for installed XKB rules and Plasma's ordered configuration.
#include "configsync.h"
#include "keyboardlayouts.h"
#include <KConfig>
#include <KConfigGroup>
#include <QJsonArray>
#include <QJsonDocument>
#include <array>
#include <memory>
#include <xkbcommon/xkbcommon.h>
#include <xkbcommon/xkbregistry.h>

namespace {
struct Field { const char *name; const char *entry; };
constexpr std::array<Field, 3> fields{{
    {"layouts", "LayoutList"}, {"variants", "VariantList"}, {"labels", "DisplayNames"}
}};

QJsonObject snapshot(KConfig &config)
{
    auto group = config.group("Layout");
    QJsonObject state;
    QJsonArray locks;
    const bool immutable = group.isImmutable() || !config.isConfigWritable(false);
    for (const auto &field : fields) {
        state[field.name] = QJsonArray::fromStringList(group.readEntry(field.entry, QStringList()));
        if (immutable || group.isEntryImmutable(field.entry))
            locks.append(QLatin1String(field.name));
    }
    state["locked"] = locks;
    state["scope"] = group.readEntry("SwitchMode", QStringLiteral("Global"));
    state["model"] = group.readEntry("Model", QStringLiteral("pc104"));
    if (group.readEntry("ResetOldOptions", false))
        state["options"] = group.readEntry("Options", QString());
    KConfig kwin(QStringLiteral("kwinrc"), KConfig::NoGlobals);
    state["system"] = kwin.group("Wayland").readEntry("FollowLocale1", false);
    return state;
}

QJsonObject catalog()
{
    std::unique_ptr<rxkb_context, decltype(&rxkb_context_unref)> ctx(rxkb_context_new(RXKB_CONTEXT_LOAD_EXOTIC_RULES), rxkb_context_unref);
    if (!ctx || !rxkb_context_parse_default_ruleset(ctx.get()))
        return {{"error", "unavailable"}};
    QJsonArray rows;
    for (auto *item = rxkb_layout_first(ctx.get()); item; item = rxkb_layout_next(item)) {
        const auto *description = rxkb_layout_get_description(item);
        rows.append(QJsonArray{QString::fromUtf8(rxkb_layout_get_name(item)),
                               QString::fromUtf8(rxkb_layout_get_variant(item)),
                               QString::fromUtf8(description)});
    }
    return {{"catalog", rows}};
}

bool buildable(const QJsonObject &state, const QStringList &layouts, const QStringList &variants)
{
    if (layouts.isEmpty())
        return true; // KWin resumes the session default.
    std::unique_ptr<xkb_context, decltype(&xkb_context_unref)> ctx(xkb_context_new(XKB_CONTEXT_NO_FLAGS), xkb_context_unref);
    if (!ctx)
        return false;
    const auto ids = layouts.join(',').toUtf8(), versions = variants.join(',').toUtf8();
    const auto model = state["model"].toString().toUtf8(), options = state["options"].toString().toUtf8();
    const xkb_rule_names names{nullptr, model.constData(), ids.constData(), versions.constData(),
                               state.contains("options") ? options.constData() : nullptr};
    std::unique_ptr<xkb_keymap, decltype(&xkb_keymap_unref)> map(
        xkb_keymap_new_from_names(ctx.get(), &names, XKB_KEYMAP_COMPILE_NO_FLAGS), xkb_keymap_unref);
    return map && xkb_keymap_num_layouts(map.get()) == static_cast<unsigned>(layouts.size());
}
}

QJsonObject keyboardLayouts(const QStringList &args)
{
    if (args == QStringList{"--layout-catalog"})
        return catalog();
    KConfig config(QStringLiteral("kxkbrc"), KConfig::NoGlobals);
    auto state = snapshot(config);
    if (args == QStringList{"--layout-state"})
        return {{"state", state}};
    if (args.size() != 2 || args[0] != "--write-layouts")
        return {{"error", "invalid"}};
    const auto request = QJsonDocument::fromJson(args[1].toUtf8()).object();
    if (state != request["before"].toObject())
        return {{"error", "changed"}};
    if (state["system"].toBool())
        return {{"error", "locked"}};
    const auto after = request["after"].toObject();
    auto group = config.group("Layout");
    for (const auto &field : fields) {
        if (!after[field.name].isArray())
            return {{"error", "invalid"}};
        if (state[field.name] != after[field.name] && state["locked"].toArray().contains(QLatin1String(field.name)))
            return {{"error", "locked"}};
    }
    if (!buildable(state, after["layouts"].toVariant().toStringList(), after["variants"].toVariant().toStringList()))
        return {{"error", "keymap"}};
    for (const auto &field : fields) {
        if (state[field.name] != after[field.name])
            group.writeEntry(field.entry, after[field.name].toVariant().toStringList(), KConfig::Notify);
    }
    if (!syncConfigNow(config))
        return {{"error", "write"}};
    config.reparseConfiguration();
    const auto saved = snapshot(config);
    for (const auto &field : fields) {
        if (saved[field.name] != after[field.name])
            return {{"error", "write"}};
    }
    return {{"state", saved}};
}
