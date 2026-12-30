// Plasma 6 scripting API. No screen IDs, application lists or user paths from a saved desktop.
var required = ["org.kde.plasma.icontasks", "org.kde.plasma.pager"];
required.forEach(function(id) {
    if (knownWidgetTypes.indexOf(id) < 0) throw new Error("Desktop-Komponente fehlt: " + id);
});
if (screenCount < 1) throw new Error("Kein Bildschirm vorhanden");
var old = panels(), created = [];
function owned(p) { p.currentConfigGroup = ["General"]; return p.readConfig("lumenLayout", "") === "1"; }
var foreign = old.filter(function(p) { return p.screen >= 0 && !owned(p); }).map(function(p) { return p.id; });
function panel(screen, edge, alignment, width) {
    var p = new Panel();
    created.push(p.id);
    p.screen = screen; p.location = edge; p.alignment = alignment;
    p.height = 56; p.floating = true;
    p.lengthMode = "custom"; p.minimumLength = width; p.maximumLength = width; p.length = width;
    p.hiding = edge === "bottom" ? "dodgewindows" : "none";
    p.currentConfigGroup = ["General"]; p.writeConfig("lumenLayout", "1");
    return p;
}
function widget(p, type, settings) {
    var w = p.addWidget(type);
    if (!w) throw new Error("Widget konnte nicht angelegt werden: " + type);
    w.currentConfigGroup = ["General"];
    Object.keys(settings || {}).forEach(function(key) { w.writeConfig(key, settings[key]); });
    w.reloadConfig();
    return w;
}
try {
    for (var screen = 0; screen < screenCount; screen++) {
        if(old.some(function(p){return p.screen===screen && owned(p) && p.widgets().some(function(w){return w.type==="org.kde.plasma.icontasks";});}))continue;
        var width=screenGeometry(screen).width;
        var dockWidth = Math.min(640, Math.floor(width * 0.5));
        var dock = panel(screen, "bottom", "center", dockWidth);
        widget(dock, "org.kde.plasma.icontasks", {
            launchers: ["applications:lumen-files.desktop", "applications:lumen.desktop"],
            showOnlyCurrentScreen: true
        });
        // Inside the dock: under Wayland Plasma centres every centred panel, so a second one would cover it.
        widget(dock, "org.kde.plasma.pager", {displayedText: 1});
        // What the replaced Plasma panel showed and Lumen's top bar does not. Outside Plasma's system tray the
        // layout indicator also shows a single layout, so it comes only where there is something to switch.
        var layouts = String(ConfigFile("kxkbrc", "Layout").readEntry("LayoutList"));
        if (layouts.indexOf(",") >= 0 && knownWidgetTypes.indexOf("org.kde.plasma.keyboardlayout") >= 0) widget(dock, "org.kde.plasma.keyboardlayout");
        if (hasBattery && knownWidgetTypes.indexOf("org.kde.plasma.battery") >= 0) widget(dock, "org.kde.plasma.battery");
    }
    installLumenNotificationHost();
    removeLumenTopPanels();
    // Last, when Lumen's own are in place: the panels that were there give way, as the guide and the
    // wizard say. The setup saved their configuration before.
    foreign.forEach(function(id) { var p = panelById(id); if (p) p.remove(); });
} catch (error) {
    created.forEach(function(id) { var p = panelById(id); if (p) p.remove(); });
    throw error;
}
desktops().forEach(function(d) {
    d.wallpaperPlugin = "org.kde.image";
    d.currentConfigGroup = ["Wallpaper", "org.kde.image", "General"];
    d.writeConfig("Image", options.wallpaper);
});
print(JSON.stringify(created));
