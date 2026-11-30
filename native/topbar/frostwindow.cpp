// The same compositor that blurs the topbar supplies the backdrop for native windows.
#include <QApplication>
#include <QEvent>
#include <QPointer>
#include <QPainter>
#include <QPaintEvent>
#include <QWidget>
#include <QWindow>
#include <KWindowEffects>

class WindowFrost final : public QObject {
public:
    explicit WindowFrost(QWidget *window) : QObject(window), m_widget(window) {
        // A Wayland surface must request its alpha channel before its first show.
        window->setAttribute(Qt::WA_TranslucentBackground);
        window->setAttribute(Qt::WA_StyledBackground);
        window->installEventFilter(this);
    }

    void refresh() {
        const auto design = qApp->property("lumenDesign").toString();
        auto *handle = m_widget->windowHandle();
        if (!handle) return;
        const bool enabled = (design == "frosted" || design == "frosted-dark")
            && KWindowEffects::isEffectAvailable(KWindowEffects::BlurBehind);
        if (handle == m_handle && enabled == m_enabled) return;
        m_handle = handle;
        m_enabled = enabled;
        KWindowEffects::enableBlurBehind(handle, enabled);
        m_widget->setProperty("lumenFrostEffective", enabled);
        m_widget->update();
    }

private:
    bool eventFilter(QObject *, QEvent *event) override {
        switch (event->type()) {
        case QEvent::UpdateRequest:
        case QEvent::Show:
        case QEvent::WindowActivate:
        case QEvent::StyleChange:
        case QEvent::WinIdChange: {
            refresh();
            break;
        }
        case QEvent::Paint: {
            // A translucent top-level does not receive the usual opaque palette erase.
            // Replace dirty pixels, including their alpha, before painting child widgets.
            QPainter painter(m_widget);
            painter.setCompositionMode(QPainter::CompositionMode_Source);
            const QRect area = static_cast<QPaintEvent *>(event)->rect();
            const QStringList stops = qApp->property("lumenFrostStops").toStringList();
            if (m_enabled && stops.size() == 3) {
                QLinearGradient tint(0, 0, m_widget->width(), m_widget->height() * 0.8);
                tint.setColorAt(0, QColor(stops[0]));
                tint.setColorAt(0.45, QColor(stops[1]));
                tint.setColorAt(1, QColor(stops[2]));
                painter.fillRect(area, tint);
                // A fine reflected edge separates the glass from the content behind it.
                painter.setCompositionMode(QPainter::CompositionMode_SourceOver);
                const QRect frame = m_widget->rect();
                QLinearGradient edge(frame.topLeft(), frame.bottomLeft());
                edge.setColorAt(0, QColor(245, 251, 255, 115));
                edge.setColorAt(0.55, QColor(232, 246, 255, 42));
                edge.setColorAt(1, QColor(182, 209, 222, 32));
                painter.setPen(QPen(QBrush(edge), 1));
                painter.drawRect(frame.adjusted(0, 0, -1, -1));
            } else {
                painter.fillRect(area, m_widget->palette().window());
            }
            break;
        }
        default: break;
        }
        return false;
    }
    QWidget *const m_widget;
    QPointer<QWindow> m_handle;
    bool m_enabled = false;
};

class FrostPlugin final : public QObject {
    Q_OBJECT
    Q_PLUGIN_METADATA(IID "org.lumen.desktop.WindowFrost/1.0")
Q_SIGNALS:
    void themeChanged();
public Q_SLOTS:
    bool blurAvailable() const { return KWindowEffects::isEffectAvailable(KWindowEffects::BlurBehind); }
    void watch(QObject *object) {
        if (auto *window = qobject_cast<QWidget *>(object); window && window->isWindow()) {
            auto *surface = new WindowFrost(window);
            connect(this, &FrostPlugin::themeChanged, surface, &WindowFrost::refresh);
        }
    }
};
#include "frostwindow.moc"
