#include "x11capture.h"
#include <QGuiApplication>
#include <QScopeGuard>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xrandr.h>

// Qt also grabs XI2 devices. Require the core pointer for this window so a
// legacy X client holding it cannot receive clicks meant for the selector.
// X releases the grab when the transient window is unmapped or destroyed.
bool grabX11Pointer(quintptr window) {
    auto *display = qGuiApp->nativeInterface<QNativeInterface::QX11Application>()->display();
    return XGrabPointer(display, window, False, ButtonPressMask | ButtonReleaseMask | PointerMotionMask,
                        GrabModeAsync, GrabModeAsync, None, None, CurrentTime) == GrabSuccess;
}

// XRandR coordinates stay in physical pixels even when adjacent Qt windows
// use different logical scales. Asking for output geometry reads no pixels.
QList<QRect> x11Outputs() {
    auto *native = qGuiApp->nativeInterface<QNativeInterface::QX11Application>();
    if (!native) return {};
    auto *display = native->display();
    const auto root = DefaultRootWindow(display);
    int major = 0, minor = 0;
    if (!XRRQueryVersion(display, &major, &minor) || (major == 1 && minor < 3))
        return {QRect(0, 0, DisplayWidth(display, DefaultScreen(display)), DisplayHeight(display, DefaultScreen(display)))};
    auto *resources = XRRGetScreenResourcesCurrent(display, root);
    if (!resources) return {};
    const auto release = qScopeGuard([&] { XRRFreeScreenResources(resources); });
    QList<QRect> outputs;
    for (int i = 0; i < resources->ncrtc; ++i) {
        auto *crtc = XRRGetCrtcInfo(display, resources, resources->crtcs[i]);
        if (!crtc) return {};
        const QRect rect(crtc->x, crtc->y, crtc->width, crtc->height);
        if (crtc->mode && !rect.isEmpty() && !outputs.contains(rect)) outputs.append(rect);
        XRRFreeCrtcInfo(crtc);
    }
    return outputs;
}

QImage captureX11(const QRect &area, const QList<QRect> &outputs) {
    if (area.isEmpty() || qint64(area.width()) * area.height() > 64LL * 1024 * 1024 ||
        x11Outputs() != outputs) return {};
    auto *display = qGuiApp->nativeInterface<QNativeInterface::QX11Application>()->display();
    auto *screen = DefaultScreenOfDisplay(display);
    auto *visual = DefaultVisualOfScreen(screen);
    const bool direct = visual->c_class == DirectColor;
    QList<XColor> colors;
    if (visual->c_class != TrueColor) {
        if (visual->map_entries <= 0 || visual->map_entries > 65536) return {};
        colors.resize(visual->map_entries);
        for (int i = 0; i < colors.size(); ++i) {
            const unsigned long n = i;
            const auto component = [n](unsigned long mask) { return n * (mask & -mask) & mask; };
            colors[i].pixel = direct ? component(visual->red_mask) | component(visual->green_mask) |
                                       component(visual->blue_mask) : n;
        }
        XQueryColors(display, DefaultColormapOfScreen(screen), colors.data(), colors.size());
    }
    QImage image(area.size(), QImage::Format_RGB32);
    if (image.isNull()) return {};
    image.fill(Qt::black);
    bool received = false;
    for (const auto &output : outputs) {
        const QRect part = area.intersected(output);
        if (part.isEmpty()) continue;
        XImage *tile = XGetImage(display, RootWindowOfScreen(screen), part.x(), part.y(),
                                 part.width(), part.height(), AllPlanes, ZPixmap);
        if (!tile) return {};
        const auto release = qScopeGuard([&] { XDestroyImage(tile); });
        const QPoint offset = part.topLeft() - area.topLeft();
        const auto channel = [](unsigned long pixel, unsigned long mask) {
            const auto unit = mask & -mask;
            return int(((pixel & mask) / unit) * 255 / (mask / unit));
        };
        if ((colors.isEmpty() || direct) && (!tile->red_mask || !tile->green_mask || !tile->blue_mask)) return {};
        const bool rgb = tile->red_mask == 0xff0000 && tile->green_mask == 0xff00 && tile->blue_mask == 0xff;
        for (int y = 0; y < part.height(); ++y) {
            auto *row = reinterpret_cast<QRgb *>(image.scanLine(y + offset.y())) + offset.x();
            for (int x = 0; x < part.width(); ++x) {
                const unsigned long pixel = XGetPixel(tile, x, y);
                if (colors.isEmpty()) {
                    row[x] = rgb ? (0xff000000u | pixel) :
                        qRgb(channel(pixel, tile->red_mask), channel(pixel, tile->green_mask), channel(pixel, tile->blue_mask));
                } else {
                    const auto index = [pixel, direct](unsigned long mask) {
                        return direct ? (pixel & mask) / (mask & -mask) : pixel;
                    };
                    const auto r = index(tile->red_mask), g = index(tile->green_mask), b = index(tile->blue_mask);
                    if (qMax(r, qMax(g, b)) >= static_cast<unsigned long>(colors.size())) return {};
                    row[x] = qRgb(colors[r].red >> 8, colors[g].green >> 8, colors[b].blue >> 8);
                }
            }
        }
        received = true;
    }
    return received ? image : QImage();
}
