// Explicit region selection for Lumen. Request pixels only after confirmation.
#include "x11capture.h"
#include <QApplication>
#include <QBoxLayout>
#include <QPushButton>
#include <QCloseEvent>
#include <QDBusArgument>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QDBusUnixFileDescriptor>
#include <QDeadlineTimer>
#include <QDir>
#include <QEventLoop>
#include <QFileInfo>
#include <QImage>
#include <QKeyEvent>
#include <QLabel>
#include <QMouseEvent>
#include <QMessageBox>
#include <QPainter>
#include <QScreen>
#include <QScopeGuard>
#include <QSettings>
#include <QTemporaryFile>
#include <QUuid>
#include <QWindow>
#include <LayerShellQt/Window>
#include <algorithm>
#include <cerrno>
#include <memory>
#include <optional>
#include <utility>
#include <vector>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/prctl.h>
#include <unistd.h>

class Overlay;

struct Selection {
    QEventLoop loop;
    QPoint anchor, tip;
    QRect bounds;
    QList<Overlay *> overlays;
    bool fullScreenOnly = false;
    bool x11 = false;
    QHash<QScreen *, QRect> outputs;
    QPushButton *pressedAction = nullptr;
    bool dragging = false;
    bool chosen = false;

    QRect rect() const {
        return QRect(QPoint(qMin(anchor.x(), tip.x()), qMin(anchor.y(), tip.y())),
                     QSize(qAbs(tip.x()-anchor.x()), qAbs(tip.y()-anchor.y()))).intersected(bounds);
    }
    void refresh();
    QPushButton *actionAt(const QPoint &position) const;
    void choose(const QRect &area) {
        anchor = area.topLeft();
        tip = anchor + QPoint(area.width(), area.height());
        accept();
    }
    void accept() {
        if (rect().width() < 2 || rect().height() < 2) return;
        chosen = true;
        loop.quit();
    }
};

class Overlay final : public QWidget {
    Selection &selection;
    QScreen *output;
    QLabel hint, dimensions;
    QWidget actions;
    QBoxLayout buttons;
    QPoint globalPoint(QMouseEvent *event) const {
        if (selection.x11) {
            const QPointF pos = event->globalPosition();
            auto *screen = QGuiApplication::screenAt(pos.toPoint());
            if (!screen || !selection.outputs.contains(screen)) screen = output;
            return selection.outputs.value(screen).topLeft() +
                ((pos - screen->geometry().topLeft()) * screen->devicePixelRatio()).toPoint();
        }
        return output->geometry().topLeft() + event->position().toPoint();
    }
    QRect localFrame() const {
        const QRect area = selection.rect().translated(-selection.outputs.value(output).topLeft());
        if (!selection.x11 || area.isEmpty()) return area;
        const qreal scale = output->devicePixelRatio();
        return QRect(area.topLeft() / scale, area.size() / scale);
    }
public:
    Overlay(Selection &state, QScreen *screen, bool german)
        : QWidget(nullptr, Qt::FramelessWindowHint | Qt::WindowStaysOnTopHint),
          selection(state), output(screen), hint(this), dimensions(this), actions(this),
          buttons(QBoxLayout::LeftToRight, &actions) {
        setAttribute(Qt::WA_TranslucentBackground);
        if (!state.fullScreenOnly) setCursor(Qt::CrossCursor);
        setWindowTitle(german ? "Lumen · Bildschirmbereich" : "Lumen · Screen region");
        setAccessibleName(windowTitle());
        hint.setText(german ? "Bereich ziehen   ·   Pfeile bewegen   ·   Umschalt + Pfeile skalieren   ·   Eingabe übernimmt   ·   Esc bricht ab"
                            : "Drag a region   ·   Arrows move   ·   Shift + arrows resize   ·   Enter captures   ·   Esc cancels");
        if (state.x11) setWindowFlag(Qt::X11BypassWindowManagerHint);
        const int count = state.outputs.size();
        QString all = german ? "Bildschirm aufnehmen" : "Capture screen";
        if (count == 2) {
            all = german ? "Beide Monitore aufnehmen" : "Capture both displays";
        } else if (count > 2) {
            all = german ? QString("Alle %1 Monitore aufnehmen").arg(count)
                         : QString("Capture all %1 displays").arg(count);
        }
        if (state.fullScreenOnly) {
            setWindowTitle(german ? "Lumen · Vollbildaufnahme" : "Lumen · Full-screen capture");
            setAccessibleName(windowTitle());
            hint.setText(german ? "Vollbildaufnahme   ·   Eingabe bestätigt   ·   Esc bricht ab"
                                : "Full-screen capture   ·   Enter confirms   ·   Esc cancels");
        }
        setAccessibleDescription(hint.text());
        buttons.setContentsMargins(0, 0, 0, 0);
        buttons.setSpacing(8);
        auto addAction = [this](const QString &title, auto clicked) {
            auto *button = new QPushButton(title, &actions);
            button->setCursor(Qt::PointingHandCursor);
            button->setAutoDefault(true);
            buttons.addWidget(button);
            connect(button, &QPushButton::clicked, this, clicked);
        };
        if (!state.fullScreenOnly && count > 1) {
            addAction(german ? "Diesen Monitor aufnehmen" : "Capture this display",
                      [this] { selection.choose(selection.outputs.value(output)); });
        }
        addAction(all, [this] { selection.choose(selection.bounds); });
        if (state.fullScreenOnly) {
            addAction(german ? "Abbrechen" : "Cancel", [this] { selection.loop.quit(); });
        }
        hint.setAlignment(Qt::AlignCenter);
        hint.setWordWrap(true);
        hint.setMargin(10);
        hint.setStyleSheet("QLabel { color: palette(window-text); background: palette(window); border: 1px solid palette(mid); border-radius: 8px; }");
        hint.setAttribute(Qt::WA_TransparentForMouseEvents);
        dimensions.setStyleSheet(hint.styleSheet());
        dimensions.setMargin(6);
        dimensions.setAttribute(Qt::WA_TransparentForMouseEvents);
        dimensions.hide();
        setScreen(screen);
        setGeometry(screen->geometry());
        if (QGuiApplication::platformName().startsWith("wayland")) {
            winId();
            auto layer = LayerShellQt::Window::get(windowHandle());
            layer->setScreen(screen);
            layer->setLayer(LayerShellQt::Window::LayerOverlay);
            layer->setScope("lumen-region");
            layer->setExclusiveZone(-1);
            layer->setAnchors(LayerShellQt::Window::Anchors(LayerShellQt::Window::AnchorTop) | LayerShellQt::Window::AnchorBottom |
                              LayerShellQt::Window::AnchorLeft | LayerShellQt::Window::AnchorRight);
            layer->setKeyboardInteractivity(LayerShellQt::Window::KeyboardInteractivityExclusive);
        }
        setFocusPolicy(Qt::StrongFocus);
    }
    void refresh() {
        const QRect area=selection.rect();
        const QRect visible = localFrame().intersected(rect());
        dimensions.setVisible(!visible.isEmpty());
        if (!visible.isEmpty()) {
            dimensions.setText(QStringLiteral("%1 × %2").arg(area.width()).arg(area.height()));
            dimensions.adjustSize();
            const int x=qBound(0,visible.right()+8,qMax(0,width()-dimensions.width()));
            int y=visible.bottom()+8;
            if (y+dimensions.height()>height()) y=qMax(0,visible.top()-dimensions.height()-8);
            dimensions.move(x,y);
        }
        updateX11Mask();
        update();
    }
    void updateX11Mask() {
        if (!selection.x11) return;
        // Leave the real desktop visible even on X servers without a compositor.
        QRegion controls = QRegion(hint.geometry()) + actions.geometry();
        if (!dimensions.isHidden()) controls += dimensions.geometry();
        const auto frame = localFrame();
        setMask(controls + (QRegion(frame) - frame.adjusted(3, 3, -3, -3)));
    }
protected:
    void closeEvent(QCloseEvent *e) override { selection.loop.quit(); e->accept(); }
    void resizeEvent(QResizeEvent *) override {
        const int maxWidth = qMax(1, width()-24);
        const int w = qMin(maxWidth, fontMetrics().horizontalAdvance(hint.text()) + 28);
        hint.setGeometry((width()-w)/2, 16, w, hint.heightForWidth(w));
        buttons.setDirection(QBoxLayout::LeftToRight);
        if (buttons.sizeHint().width() > maxWidth) buttons.setDirection(QBoxLayout::TopToBottom);
        const auto size = buttons.sizeHint();
        actions.setGeometry((width()-size.width())/2, hint.geometry().bottom()+9, size.width(), size.height());
        updateX11Mask();
    }
    void paintEvent(QPaintEvent *) override {
        QPainter p(this);
        p.setCompositionMode(QPainter::CompositionMode_Source);
        p.fillRect(rect(), selection.x11 ? palette().window().color() : QColor(0, 0, 0, 76));
        const QRect r = localFrame();
        if (r.isEmpty()) return;
        p.fillRect(r, Qt::transparent);
        p.setPen(QPen(Qt::black, 3));
        p.drawRect(r.adjusted(0,0,-1,-1));
        p.setPen(QPen(Qt::white, 1));
        p.drawRect(r.adjusted(0,0,-1,-1));
    }
    void mousePressEvent(QMouseEvent *e) override {
        if (e->button()==Qt::RightButton) { selection.loop.quit(); return; }
        if (selection.x11 && e->button()==Qt::LeftButton) {
            // The X11 grab belongs to one window even when a button on a
            // different display was clicked.
            selection.pressedAction = selection.actionAt(e->globalPosition().toPoint());
            if (selection.pressedAction) {
                selection.pressedAction->setDown(true);
                return;
            }
        }
        if (selection.fullScreenOnly || e->button()!=Qt::LeftButton) return;
        selection.dragging=true;
        selection.anchor=selection.tip=globalPoint(e);
        selection.refresh();
    }
    void mouseMoveEvent(QMouseEvent *e) override {
        if (!selection.dragging) return;
        selection.tip=globalPoint(e);
        selection.refresh();
    }
    void mouseReleaseEvent(QMouseEvent *e) override {
        if (selection.pressedAction && e->button()==Qt::LeftButton) {
            auto *button = std::exchange(selection.pressedAction, nullptr);
            button->setDown(false);
            if (button == selection.actionAt(e->globalPosition().toPoint())) button->click();
            return;
        }
        if (!selection.dragging || e->button()!=Qt::LeftButton) return;
        selection.dragging=false;
        selection.tip=globalPoint(e);
        selection.refresh();
        selection.accept();
    }
    void keyPressEvent(QKeyEvent *e) override {
        if (e->key()==Qt::Key_Escape) { selection.loop.quit(); return; }
        if (e->key()==Qt::Key_Return || e->key()==Qt::Key_Enter) {
            if (selection.fullScreenOnly) selection.choose(selection.bounds);
            else selection.accept();
            return;
        }
        if (selection.fullScreenOnly) return;
        QPoint delta;
        switch (e->key()) {
        case Qt::Key_Left:  delta.setX(-1); break;
        case Qt::Key_Right: delta.setX(1); break;
        case Qt::Key_Up:    delta.setY(-1); break;
        case Qt::Key_Down:  delta.setY(1); break;
        default: return;
        }
        if (selection.rect().isEmpty()) {
            const auto size = QPoint(160, 100) * (selection.x11 ? output->devicePixelRatio() : 1);
            selection.anchor = selection.outputs.value(output).center() - size / 2;
            selection.tip = selection.anchor + size;
        }
        const QRect current=selection.rect();
        const QRect next = e->modifiers() & Qt::ShiftModifier
            ? QRect(current.topLeft(), current.size()+QSize(delta.x(),delta.y()))
            : current.translated(delta);
        if (next.width()<2 || next.height()<2 || !selection.bounds.contains(next)) return;
        selection.anchor=next.topLeft();
        selection.tip=selection.anchor+QPoint(next.width(),next.height());
        selection.refresh();
    }
};

void Selection::refresh() {
    for (auto *overlay : overlays) overlay->refresh();
}

QPushButton *Selection::actionAt(const QPoint &position) const {
    for (auto *overlay : overlays)
        if (auto *button = qobject_cast<QPushButton *>(overlay->childAt(overlay->mapFromGlobal(position))))
            return button;
    return nullptr;
}

static std::optional<QRect> selectRegion(bool german, bool fullScreenOnly, const QList<QScreen *> &screens,
                                         const QList<QRect> &nativeOutputs) {
    Selection state;
    state.fullScreenOnly = fullScreenOnly;
    state.x11 = !nativeOutputs.isEmpty();
    for (auto *screen : screens) {
        QRect area = screen->geometry();
        if (state.x11) {
            const auto match = std::find_if(nativeOutputs.cbegin(), nativeOutputs.cend(),
                [&](const QRect &r) { return r.topLeft() == area.topLeft(); });
            if (match == nativeOutputs.cend()) return std::nullopt;
            area = *match;
        }
        state.outputs.insert(screen, area);
        state.bounds |= area;
    }
    bool layoutChanged = false;
    auto geometryChanged = [&] { layoutChanged = true; state.loop.quit(); };
    QObject::connect(qApp, &QGuiApplication::screenRemoved, &state.loop, geometryChanged);
    QObject::connect(qApp, &QGuiApplication::screenAdded, &state.loop, geometryChanged);
    std::vector<std::unique_ptr<Overlay>> overlays;
    for (auto *screen : screens) {
        auto widget=std::make_unique<Overlay>(state, screen, german);
        state.overlays.append(widget.get());
        QObject::connect(screen, &QScreen::geometryChanged, &state.loop, geometryChanged);
        widget->show();
        widget->setFocus(Qt::OtherFocusReason);
        overlays.emplace_back(std::move(widget));
    }
    if (overlays.empty()) return std::nullopt;
    if (state.x11) {
        // A shaped window leaves holes. Own pointer and keyboard for the
        // selection so clicks in those holes cannot reach another app.
        QGuiApplication::sync();
        auto *active = overlays.front().get();
        for (const auto &widget : overlays)
            if (widget->geometry().contains(QCursor::pos())) active = widget.get();
        auto *window = active->windowHandle();
        window->requestActivate();
        if (!grabX11Pointer(window->winId()) || !window->setMouseGrabEnabled(true) ||
            !window->setKeyboardGrabEnabled(true)) return std::nullopt;
    }
    if (!layoutChanged) state.loop.exec();
    for (auto &widget : overlays) widget->hide();
    overlays.clear();
    QGuiApplication::sync();
    return !layoutChanged && state.chosen ? state.rect() : QRect();
}

static QVariantMap requestPixels(const QRect &r, const QUuid &window, int output) {
    auto msg = QDBusMessage::createMethodCall("org.kde.KWin.ScreenShot2", "/org/kde/KWin/ScreenShot2",
                                               "org.kde.KWin.ScreenShot2", window.isNull() ? "CaptureArea" : "CaptureWindow");
    QVariantMap options{{"include-cursor", false}, {"native-resolution", true}};
    if (window.isNull()) {
        options.insert("hide-caller-windows", true);
        msg << r.x() << r.y() << uint(r.width()) << uint(r.height());
    } else {
        options.insert("include-decoration", true);
        options.insert("include-shadow", false);
        msg << window.toString();
    }
    msg << options << QVariant::fromValue(QDBusUnixFileDescriptor(output));
    const auto reply=QDBusConnection::sessionBus().call(msg, QDBus::Block, 8000);
    if (reply.type()!=QDBusMessage::ReplyMessage || reply.arguments().size()!=1) {
        qWarning().noquote() << "KWin region capture failed" << reply.errorName();
        return {};
    }
    return qdbus_cast<QVariantMap>(reply.arguments().first());
}

static bool publishCapture(const QString &source, const QString &target, const QFileInfo &requested) {
    const auto parent = requested.absoluteDir().canonicalPath();
    if (parent.isEmpty() || parent != QFileInfo(target).absoluteDir().canonicalPath()) return false;
    // Publish a complete, owner-only file without replacing an existing name.
    return ::link(QFile::encodeName(source), QFile::encodeName(target)) == 0;
}

static bool savePng(const QImage &image, const QString &target, const QFileInfo &requested) {
    QTemporaryFile file(QFileInfo(target).absoluteDir().filePath(".lumen-region-XXXXXX"));
    if (image.isNull() || !file.open() || !image.save(&file, "PNG") || !file.flush()) return false;
    return publishCapture(file.fileName(), target, requested);
}

static bool saveCapture(const QRect &r, const QUuid &window, const QString &target, const QFileInfo &requested) {
    int pipeFd[2];
    if (pipe2(pipeFd, O_CLOEXEC)!=0) return false;
    QFile stream;
    if (!stream.open(pipeFd[0], QIODevice::ReadOnly | QIODevice::Unbuffered, QFileDevice::AutoCloseHandle)) {
        close(pipeFd[0]); close(pipeFd[1]); return false;
    }
    const auto meta=requestPixels(r, window, pipeFd[1]);
    close(pipeFd[1]);
    const int width=meta.value("width").toInt(), height=meta.value("height").toInt();
    const int stride=meta.value("stride").toInt(), format=meta.value("format").toInt();
    const qint64 size=qint64(stride)*height;
    if (meta.value("type").toString()!="raw" || width<=0 || height<=0 || stride<=0 ||
        format<=QImage::Format_Invalid || format>=QImage::NImageFormats || size>256LL*1024*1024) return false;
    const auto imageFormat=static_cast<QImage::Format>(format);
    const int depth=QImage::toPixelFormat(imageFormat).bitsPerPixel();
    if (!depth || qint64(stride)*8 < qint64(width)*depth) return false;
    QByteArray bytes(size, Qt::Uninitialized);
    QDeadlineTimer deadline(10000);
    pollfd readable{pipeFd[0], POLLIN, 0};
    for (qint64 received=0;received<size;) {
        if (deadline.hasExpired()) return false;
        int ready=poll(&readable, 1, int(deadline.remainingTime()));
        if (ready<0 && errno==EINTR) continue;
        if (ready<=0) return false;
        auto count=::read(pipeFd[0], bytes.data()+received, size-received);
        if (count<0 && errno==EINTR) continue;
        if (count<=0) return false;
        received+=count;
    }
    const QImage image(reinterpret_cast<const uchar *>(bytes.constData()), width, height, stride, imageFormat);
    return savePng(image, target, requested);
}

// Keep the window identity stable while the confirmation takes keyboard focus.
static QVariantMap captureWindowInfo(const QUuid &id) {
    auto msg = QDBusMessage::createMethodCall("org.kde.KWin", "/KWin", "org.kde.KWin", "getWindowInfo");
    msg << id.toString();
    const auto reply = QDBusConnection::sessionBus().call(msg, QDBus::Block, 2500);
    if (reply.type() != QDBusMessage::ReplyMessage || reply.arguments().size() != 1) return {};
    const auto info = qdbus_cast<QVariantMap>(reply.arguments().first());
    const int type = info.value("type", -1).toInt();
    if (QUuid(info.value("uuid").toString()) != id || (type != 0 && type != 5) ||
        info.value("minimized").toBool() || info.value("excludeFromCapture").toBool()) return {};
    return info;
}

static int captureWindow(const QUuid &id, bool german, const QString &target, const QFileInfo &requested) {
    const auto info = captureWindowInfo(id);
    if (info.isEmpty()) return 1;
    const auto caption = info.value("caption").toString().simplified();
    QMessageBox dialog;
    dialog.setWindowTitle(german ? "Lumen · Bildschirmfoto" : "Lumen · Screenshot");
    dialog.setTextFormat(Qt::PlainText);
    const auto label = dialog.fontMetrics().elidedText(caption.isEmpty() ? info.value("resourceClass").toString() : caption,
                                                       Qt::ElideMiddle, dialog.screen()->availableGeometry().width() / 2);
    dialog.setText((german ? QStringLiteral("Dieses Fenster aufnehmen?") : QStringLiteral("Capture this window?"))
                   + QStringLiteral("\n\n") + label);
    auto *capture = dialog.addButton(german ? "Fenster aufnehmen" : "Capture window", QMessageBox::AcceptRole);
    auto *cancel = dialog.addButton(german ? "Abbrechen" : "Cancel", QMessageBox::RejectRole);
    dialog.setDefaultButton(capture);
    dialog.setEscapeButton(cancel);
    dialog.exec();
    if (dialog.clickedButton() != capture) return 2;
    const auto current = captureWindowInfo(id);
    if (current.isEmpty() || current.value("pid") != info.value("pid") ||
        current.value("resourceClass") != info.value("resourceClass")) return 1;
    return saveCapture({}, id, target, requested) ? 0 : 1;
}

int main(int argc, char **argv) {
    const pid_t parent=getppid();
    if (prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid()!=parent) return 1;
    // An X11-hosted launcher on Wayland still needs the compositor picker.
    const bool waylandSession = qEnvironmentVariable("XDG_SESSION_TYPE") == "wayland" ||
                                !qEnvironmentVariableIsEmpty("WAYLAND_DISPLAY");
    if (waylandSession && qgetenv("QT_QPA_PLATFORM") == "xcb") qputenv("QT_QPA_PLATFORM", "wayland;xcb");
    QApplication app(argc, argv);
    app.setDesktopFileName("lumen-region");
    const bool fullScreen = argc == 3 && QString::fromLocal8Bit(argv[1]) == "--screen";
    const QUuid window = argc == 4 && QString::fromLocal8Bit(argv[1]) == "--window"
        ? QUuid(QString::fromLocal8Bit(argv[2])) : QUuid();
    if (!fullScreen && window.isNull() && (argc != 2 || QString::fromLocal8Bit(argv[1]).startsWith("--"))) return 1;
    app.setQuitOnLastWindowClosed(false);
    const QFileInfo requested(QString::fromLocal8Bit(argv[argc-1]));
    // Keep the destination directory fixed while the person chooses a monitor.
    const int folder = ::open(QFile::encodeName(requested.absolutePath()), O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (folder < 0) return 1;
    const auto closeFolder = qScopeGuard([folder] { ::close(folder); });
    const QString target = QStringLiteral("/proc/self/fd/%1/").arg(folder) + requested.fileName();
    if (QFileInfo::exists(target) || QFileInfo(target).isSymLink()) return 1;
    auto language=qEnvironmentVariable("LUMEN_LANGUAGE",
        QSettings("Lumen","Assistant").value("uiLanguage", "system").toString());
    if (language=="system") language=QLocale().name();
    const bool german = language.startsWith("de");
    const bool x11 = QGuiApplication::platformName() == "xcb";
    if (x11 && waylandSession) return 1;
    if (!x11 && !QGuiApplication::platformName().startsWith("wayland")) return 1;
    if (!QGuiApplication::primaryScreen()) return 1;
    if (!window.isNull()) return captureWindow(window, german, target, requested);
    const auto screens = x11 ? QGuiApplication::primaryScreen()->virtualSiblings() : QGuiApplication::screens();
    const auto outputs = x11 ? x11Outputs() : QList<QRect>{};
    if (x11 && outputs.isEmpty()) return 1;
    const auto region=selectRegion(german, fullScreen, screens, outputs);
    if (!region) return 1;
    if (region->isEmpty()) return 2;
    if (x11) return savePng(captureX11(*region, outputs), target, requested) ? 0 : 1;
    return saveCapture(*region, {}, target, requested) ? 0 : 1;
}
