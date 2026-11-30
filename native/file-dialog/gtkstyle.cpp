// GTK and GSettings are confined to this short-lived helper process.
#include <gtk/gtk.h>
#include "gtkstyle.h"
#include <QJsonArray>
#include <memory>

namespace {
QJsonObject error(const char *code) { return {{"error", code}}; }

QJsonValue snapshot(GtkWidget *widget, int width)
{
    GtkWidget *window = gtk_offscreen_window_new();
    gtk_container_set_border_width(GTK_CONTAINER(window), 6);
    gtk_widget_set_size_request(widget, width, 30);
    gtk_container_add(GTK_CONTAINER(window), widget);
    gtk_widget_show_all(window);
    while (gtk_events_pending())
        gtk_main_iteration();
    GtkRequisition size;
    gtk_widget_get_preferred_size(window, nullptr, &size);
    GtkAllocation bounds {0, 0, size.width, size.height};
    if (bounds.width < 1 || bounds.height < 1 || bounds.width > 512 || bounds.height > 192) {
        gtk_widget_destroy(window);
        return {};
    }
    gtk_widget_size_allocate(window, &bounds);
    auto *surface = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, bounds.width, bounds.height);
    auto *context = cairo_create(surface);
    gtk_widget_draw(window, context);
    cairo_destroy(context);
    QByteArray bytes;
    const auto append = [](void *out, const unsigned char *data, unsigned int count) {
        static_cast<QByteArray *>(out)->append(reinterpret_cast<const char *>(data), count);
        return CAIRO_STATUS_SUCCESS;
    };
    const auto result = cairo_surface_write_to_png_stream(surface, append, &bytes);
    cairo_surface_destroy(surface);
    gtk_widget_destroy(window);
    const QJsonValue image = result == CAIRO_STATUS_SUCCESS ? QJsonValue(QString::fromLatin1(bytes.toBase64())) : QJsonValue();
    return image;
}

QJsonObject preview(const QString &theme)
{
    // GTK_THEME is a process override. Do not write to GtkSettings or the user's session.
    qputenv("GTK_THEME", theme.toUtf8());
    if (!gtk_init_check(nullptr, nullptr)) return error("preview");
    g_object_set(gtk_settings_get_default(), "gtk-enable-animations", FALSE, nullptr);
    auto check = gtk_check_button_new_with_label(qgetenv("LUMEN_LANGUAGE") == "de" ? "Ein" : "On");
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(check), TRUE);
    auto slider = gtk_scale_new_with_range(GTK_ORIENTATION_HORIZONTAL, 0, 100, 1);
    gtk_scale_set_draw_value(GTK_SCALE(slider), FALSE);
    gtk_range_set_value(GTK_RANGE(slider), 65);
    QJsonArray images {snapshot(gtk_button_new_with_label("OK"), 88), snapshot(check, 72), snapshot(slider, 100)};
    for (const auto &image : images)
        if (!image.isString()) return error("preview");
    return {{"images", images}};
}
}

QJsonObject gtkStyle(const QStringList &args)
{
    if (args.size() == 2 && args[0] == "--gtk-preview")
        return preview(args[1]);
    const bool set = args.size() == 4 && args[0] == "--gtk-set" &&
                     (args[3] == "explicit" || args[3] == "default");
    const bool reset = args.size() == 2 && args[0] == "--gtk-reset";
    if (args != QStringList{"--gtk-state"} && !set && !reset)
        return error("invalid");
    auto source = g_settings_schema_source_get_default();
    auto schema = source ? g_settings_schema_source_lookup(source, "org.gnome.desktop.interface", TRUE) : nullptr;
    if (!schema) return error("unavailable");
    std::unique_ptr<GSettings, decltype(&g_object_unref)> settings(g_settings_new_full(schema, nullptr, nullptr), g_object_unref);
    g_settings_schema_unref(schema);
    const auto read = [&]() {
        auto raw = g_settings_get_string(settings.get(), "gtk-theme");
        auto value = QString::fromUtf8(raw);
        g_free(raw);
        return value;
    };
    const bool locked = !g_settings_is_writable(settings.get(), "gtk-theme");
    const auto userSet = [&]() {
        std::unique_ptr<GVariant, decltype(&g_variant_unref)> userValue(
            g_settings_get_user_value(settings.get(), "gtk-theme"), g_variant_unref);
        return bool(userValue);
    };
    if (set || reset) {
        if (locked) return error("locked");
        if (read() != args[1] || userSet() != (reset || args[3] == "explicit")) return error("changed");
        if (reset)
            g_settings_reset(settings.get(), "gtk-theme");
        else if (!g_settings_set_string(settings.get(), "gtk-theme", args[2].toUtf8().constData()))
            return error("write");
        g_settings_sync();
        if (userSet() != set || (set && read() != args[2])) return error("write");
    }
    return {{"theme", read()}, {"locked", locked}, {"userSet", userSet()}};
}
