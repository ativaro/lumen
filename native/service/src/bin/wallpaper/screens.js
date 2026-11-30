// Runs in one Plasma event-loop turn so a changed desktop cannot receive a pending edit.
(function (edit) {
    const activity = currentActivity();
    const screens = desktopsForActivity(activity).filter(d => d.screen >= 0 && d.screen < screenCount);
    function snapshot(d) {
        const rect = screenGeometry(d.screen);
        const plugin = d.wallpaperPlugin;
        d.currentConfigGroup = ["Wallpaper", plugin, "General"];
        return {id: d.id, screen: d.screen, activity: activity, plugin: plugin, readOnly: locked || d.locked,
                image: plugin === "org.kde.image" ? String(d.readConfig("Image", "")) : "",
                x: rect.x, y: rect.y, width: rect.width, height: rect.height};
    }
    if (!edit) {
        print(JSON.stringify({screens: screens.map(snapshot)}));
        return;
    }
    const desktop = screens.find(d => d.id === edit.before.id);
    if (!desktop || Object.entries(snapshot(desktop)).some(([k, v]) => edit.before[k] !== v)) {
        print('{"error":"changed"}');
        return;
    }
    if (locked || desktop.locked) {
        print('{"error":"locked"}');
        return;
    }
    desktop.wallpaperPlugin = "org.kde.image";
    desktop.currentConfigGroup = ["Wallpaper", "org.kde.image", "General"];
    desktop.writeConfig("Image", edit.uri);
    print('{"accepted":true}');
})
