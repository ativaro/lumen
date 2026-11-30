#include "audioindicator.h"
#include <KWindowEffects>
#include <LayerShellQt/Window>
#include <QGuiApplication>
#include <QPainterPath>
#include <QQmlComponent>
#include <QQmlEngine>
#include <QQuickWindow>
#include <QScreen>
#include <outputorderwatcher.h>
#include <algorithm>

AudioIndicator::AudioIndicator(QQmlEngine &engine)
    : engine(engine), order(new OutputOrderWatcher(this))
{
    connect(qGuiApp, &QGuiApplication::screenRemoved, this, [this](QScreen *screen) {
        if (window && window->screen() == screen) window.reset();
    });
}

AudioIndicator::~AudioIndicator() = default;

bool AudioIndicator::ShowLevel(bool microphone, int level, int maximum, bool muted)
{
    if (level < 0 || (maximum != 100 && maximum != 150)) return false;
    auto *screen = QGuiApplication::primaryScreen();
    const auto outputs = order->outputOrder();
    const auto monitors = QGuiApplication::screens();
    for (const auto &name : outputs) {
        const auto match = std::find_if(monitors.begin(), monitors.end(), [&](QScreen *s) { return s->name() == name; });
        if (match != monitors.end()) { screen = *match; break; }
    }
    if (!screen) return false;
    if (!window || window->screen() != screen) {
        QQmlComponent component(&engine, QUrl(QStringLiteral("qrc:/lumen/AudioIndicator.qml")));
        std::unique_ptr<QObject> object(component.create());
        auto *view = qobject_cast<QQuickWindow *>(object.get());
        if (!view) { qWarning().noquote() << component.errorString(); return false; }
        object.release();
        window.reset(view);
        window->setScreen(screen);
        auto *layer = LayerShellQt::Window::get(view);
        layer->setScreen(screen);
        layer->setScope(QStringLiteral("lumen-audio-indicator"));
        layer->setLayer(LayerShellQt::Window::LayerOverlay);
        layer->setAnchors(LayerShellQt::Window::AnchorBottom);
        layer->setMargins(QMargins(0, 0, 0, 32));
        layer->setExclusiveZone(0);
        layer->setKeyboardInteractivity(LayerShellQt::Window::KeyboardInteractivityNone);
        layer->setActivateOnShow(false);
    }
    window->setProperty("microphone", microphone);
    window->setProperty("level", level);
    window->setProperty("maximum", maximum);
    window->setProperty("muted", muted);
    window->show();
    const bool frost = window->property("wantsFrost").toBool() && KWindowEffects::isEffectAvailable(KWindowEffects::BlurBehind);
    if (frost || window->property("frostedBackdrop").toBool()) {
        const int radius = window->property("surfaceRadius").toInt();
        QPainterPath shape;
        shape.addRoundedRect(0, 0, window->width(), window->height(), radius, radius);
        KWindowEffects::enableBlurBehind(window.get(), frost, QRegion(shape.toFillPolygon().toPolygon()));
        window->setProperty("frostedBackdrop", frost);
    }
    return QMetaObject::invokeMethod(window.get(), "restart");
}
