#include "displayoutputsx11.h"

#include <QGuiApplication>
#include <QPoint>
#include <QScopeGuard>
#include <X11/extensions/Xrandr.h>

QVariantList activeX11Outputs() {
    auto *native = qGuiApp->nativeInterface<QNativeInterface::QX11Application>();
    if (!native) return {};
    auto *display = native->display();
    int major = 0, minor = 0;
    if (!display || !XRRQueryVersion(display, &major, &minor) || major < 1 || (major == 1 && minor < 3)) return {};

    QMap<QString, QVariantMap> outputs;
    for (int index = 0; index < ScreenCount(display); ++index) {
        const auto root = RootWindow(display, index);
        auto *resources = XRRGetScreenResourcesCurrent(display, root);
        if (!resources) return {};
        const auto freeResources = qScopeGuard([&] { XRRFreeScreenResources(resources); });
        const auto primary = XRRGetOutputPrimary(display, root);
        QHash<QPoint, QString> origins;
        for (int i = 0; i < resources->ncrtc; ++i) {
            auto *crtc = XRRGetCrtcInfo(display, resources, resources->crtcs[i]);
            if (!crtc) return {};
            const auto freeCrtc = qScopeGuard([&] { XRRFreeCrtcInfo(crtc); });
            if (!crtc->mode || !crtc->width || !crtc->height) continue;
            for (int j = 0; j < crtc->noutput; ++j) {
                const auto id = crtc->outputs[j];
                auto *output = XRRGetOutputInfo(display, resources, id);
                if (!output) return {};
                const auto freeOutput = qScopeGuard([&] { XRRFreeOutputInfo(output); });
                // An active virtual/forced output can report no physical cable. Both
                // sides of the CRTC assignment and the running mode prove scanout.
                if (output->crtc != resources->crtcs[i]) return {};
                const QString name = QString::fromUtf8(output->name, output->nameLen);
                if (name.isEmpty() || outputs.contains(name)) return {};

                const QPoint origin(crtc->x, crtc->y);
                const bool mirrored = origins.contains(origin);
                if (mirrored) outputs[origins[origin]].insert(QStringLiteral("replicated"), true);
                else origins.insert(origin, name);
                outputs.insert(name, {{QStringLiteral("name"), name}, {QStringLiteral("primary"), id == primary},
                    {QStringLiteral("connected"), output->connection == RR_Connected},
                    {QStringLiteral("width"), crtc->width}, {QStringLiteral("height"), crtc->height},
                    {QStringLiteral("replicated"), mirrored}});
            }
        }
    }
    QVariantList rows;
    rows.reserve(outputs.size());
    for (const auto &output : outputs) rows.append(output);
    return rows;
}
