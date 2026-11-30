// The settings page supplies the same connector/number pairs it shows in its monitor list.
#include "displayoutputsx11.h"
#include <LayerShellQt/Window>
#include <KWindowEffects>
#include <KX11Extras>
#include <QApplication>
#include <QFontMetrics>
#include <QPainter>
#include <QPointer>
#include <QPainterPath>
#include <QScreen>
#include <QSet>
#include <QTimer>
#include <QWaylandClientExtension>
#include <QWidget>
#include <QWindow>
#include <wayland-util.h>
#include <memory>
#include <vector>

namespace {

// Query Qt's current registry without a roundtrip. LayerShellQt owns the binding.
class LayerSupport final : public QWaylandClientExtension {
public:
    LayerSupport() : QWaylandClientExtension(1) { initialize(); }
    const wl_interface *extensionInterface() const override {
        static constexpr wl_interface protocol{"zwlr_layer_shell_v1", 1, 0, nullptr, 0, nullptr};
        return &protocol;
    }
    void bind(wl_registry *, int, int) override {}
};

class Badge final : public QWidget {
public:
    Badge(QWidget *owner, QScreen *output, int number, int radius, bool wayland)
        : QWidget(nullptr, Qt::Tool | Qt::FramelessWindowHint | Qt::WindowDoesNotAcceptFocus
                  | Qt::WindowTransparentForInput | Qt::WindowStaysOnTopHint),
          number(QString::number(number)), connector(output->name()), radius(wayland || KX11Extras::compositingActive() ? radius : 0) {
        if (!wayland) setWindowFlag(Qt::X11BypassWindowManagerHint);
        setAttribute(Qt::WA_TranslucentBackground);
        setAttribute(Qt::WA_ShowWithoutActivating);
        setAttribute(Qt::WA_TransparentForMouseEvents);
        setAttribute(Qt::WA_QuitOnClose, false);
        setFocusPolicy(Qt::NoFocus);
        setFont(owner->font());
        setPalette(owner->palette());
        headline = font();
        const qreal base = headline.pointSizeF();
        if (base > 0) headline.setPointSizeF(base * 3);
        else headline.setPixelSize(qMax(1, headline.pixelSize()) * 3);
        headline.setWeight(QFont::DemiBold);

        const QString title = QStringLiteral("Lumen · %1 · %2").arg(this->number, connector);
        setWindowTitle(title);
        setAccessibleName(title);
        setScreen(output);
        side = qMin(24, output->geometry().width() / 8);
        const int usable = qMax(1, output->geometry().width() - 2 * side);
        const QFontMetrics nameMetrics(font()), digits(headline);
        const int naturalWidth = qMax(digits.horizontalAdvance(this->number), nameMetrics.horizontalAdvance(connector)) + 2;
        const int width = qMin(usable, naturalWidth);
        const int nameHeight = width >= naturalWidth ? nameMetrics.height()
            : nameMetrics.boundingRect(QRect(0, 0, width, 0), Qt::AlignCenter | Qt::TextWrapAnywhere, connector).height();
        setFixedSize(width + 2 * side, digits.height() + 8 + nameHeight + 32);
        move(output->geometry().center() - rect().center());
        if (wayland) {
            winId();
            auto *layer = LayerShellQt::Window::get(windowHandle());
            layer->setScope(QStringLiteral("lumen-display-identification"));
            layer->setScreen(output);
            layer->setLayer(LayerShellQt::Window::LayerOverlay);
            layer->setKeyboardInteractivity(LayerShellQt::Window::KeyboardInteractivityNone);
            layer->setActivateOnShow(false);
            layer->setAnchors(LayerShellQt::Window::AnchorNone);
            layer->setExclusiveZone(-1);
            layer->setCloseOnDismissed(true);
        }
    }

protected:
    void showEvent(QShowEvent *event) override {
        QWidget::showEvent(event);
        const auto stops = qApp->property("lumenFrostStops").toStringList();
        if (stops.size() == 3 && KWindowEffects::isEffectAvailable(KWindowEffects::BlurBehind)) {
            QLinearGradient gradient(0, 0, width(), height());
            gradient.setColorAt(0, QColor(stops[0]));
            gradient.setColorAt(.45, QColor(stops[1]));
            gradient.setColorAt(1, QColor(stops[2]));
            surface = QBrush(gradient);
            QPainterPath shape;
            shape.addRoundedRect(rect(), radius, radius);
            KWindowEffects::enableBlurBehind(windowHandle(), true, QRegion(shape.toFillPolygon().toPolygon()));
        } else {
            surface = palette().window();
        }
    }

    void paintEvent(QPaintEvent *) override {
        QPainter painter(this);
        painter.setRenderHint(QPainter::Antialiasing);
        painter.setBrush(surface);
        painter.setPen(palette().mid().color());
        painter.drawRoundedRect(QRectF(rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius);
        painter.setPen(palette().windowText().color());
        painter.setFont(headline);
        const int digits = painter.fontMetrics().height();
        painter.drawText(QRect(0, 16, width(), digits), Qt::AlignCenter, number);
        painter.setFont(font());
        painter.drawText(rect().adjusted(side, 16 + digits + 8, -side, -16), Qt::AlignCenter | Qt::TextWrapAnywhere, connector);
    }

private:
    QString number, connector;
    int radius, side;
    QBrush surface;
    QFont headline;
};
}

class DisplayIdentificationPlugin final : public QObject {
    Q_OBJECT
    Q_PLUGIN_METADATA(IID "org.lumen.desktop.DisplayIdentification/1.0")
public:
    DisplayIdentificationPlugin() {
        timer.setSingleShot(true);
        timer.setTimerType(Qt::PreciseTimer);
        connect(&timer, &QTimer::timeout, this, &DisplayIdentificationPlugin::reset);
        connect(qApp, &QGuiApplication::screenAdded, this, &DisplayIdentificationPlugin::reset);
        connect(qApp, &QGuiApplication::screenRemoved, this, &DisplayIdentificationPlugin::reset);
        connect(qApp, &QCoreApplication::aboutToQuit, this, &DisplayIdentificationPlugin::reset);
    }

public Q_SLOTS:
    QVariantList x11Outputs() const { return activeX11Outputs(); }

    void clear(QObject *page) {
        if (page == owner) reset();
    }

    bool showOutputs(QObject *page, const QVariantMap &labels, int radius) {
        auto *widget = qobject_cast<QWidget *>(page);
        const auto platform = QGuiApplication::platformName();
        const bool wayland = platform.startsWith(QLatin1String("wayland"));
        auto screens = QGuiApplication::screens();
        if (platform == QLatin1String("xcb")) {
            QSet<QString> active;
            for (const auto &output : activeX11Outputs()) {
                const auto row = output.toMap();
                if (row.value(QStringLiteral("replicated")).toBool()) {
                    clear(page);
                    return false;
                }
                active.insert(row.value(QStringLiteral("name")).toString());
            }
            // A RandR monitor without a connector must never get a badge.
            screens.removeIf([&](QScreen *screen) { return !active.contains(screen->name()); });
            if (active.size() != labels.size()) {
                clear(page);
                return false;
            }
        }
        if (!widget || labels.isEmpty() || screens.size() != labels.size()
            || (!wayland && platform != QLatin1String("xcb"))
            || (wayland && !LayerSupport().isActive())) {
            clear(page);
            return false;
        }
        QSet<int> numbers;
        QSet<QPoint> origins;
        for (auto *screen : screens) {
            const int number = labels.value(screen->name()).toInt();
            const auto geometry = screen->geometry();
            if (number < 1 || numbers.contains(number) || geometry.isEmpty() || (wayland && origins.contains(geometry.topLeft()))) {
                clear(page);
                return false;
            }
            numbers.insert(number);
            origins.insert(geometry.topLeft());
        }
        if (owner != widget || labels != mapping) {
            reset();
            owner = widget;
            ownerDestroyed = connect(widget, &QObject::destroyed, this, &DisplayIdentificationPlugin::reset);
            mapping = labels;
            for (auto *screen : screens) {
                auto badge = std::make_unique<Badge>(widget, screen, labels.value(screen->name()).toInt(), radius, wayland);
                connect(screen, &QScreen::geometryChanged, badge.get(), [this] { reset(); });
                badges.push_back(std::move(badge));
            }
            for (auto &badge : badges) badge->show();
        }
        timer.start(3000);
        return true;
    }

private:
    void reset() {
        timer.stop();
        disconnect(ownerDestroyed);
        ownerDestroyed = {};
        owner = nullptr;
        mapping.clear();
        badges.clear();
    }

    QTimer timer;
    QPointer<QWidget> owner;
    QMetaObject::Connection ownerDestroyed;
    QVariantMap mapping;
    std::vector<std::unique_ptr<Badge>> badges;
};

#include "displayidentification.moc"
