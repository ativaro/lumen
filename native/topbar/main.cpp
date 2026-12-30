// SPDX-License-Identifier: MIT
#include "appmenu.h"
#include "audioindicator.h"
#include "paneldata.h"
#include "tray.h"
#include "volumekeys.h"
#include <QApplication>
#include <QCommandLineParser>
#include <QDBusConnection>
#include <QDBusConnectionInterface>
#include <QMap>
#include <QQmlComponent>
#include <QQmlContext>
#include <QQmlEngine>
#include <QQuickWindow>
#include <QScreen>
#include <LayerShellQt/Window>
#include <QTimer>
#include <atomic>
#include <chrono>
#include <csignal>
#include <execinfo.h>
#include <pthread.h>
#include <thread>
#include <unistd.h>

namespace {
std::atomic<qint64> heartbeat{0};
qint64 now(){return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();}
// Runs on the main thread while it stands still and writes where it waits to the journal.
void stack(int){
    static const char header[]="Lumen Topbar steht still; Hauptthread wartet hier:\n";
    [[maybe_unused]] const auto written=write(STDERR_FILENO,header,sizeof header-1);
    void *frames[64];backtrace_symbols_fd(frames,backtrace(frames,64),STDERR_FILENO);
}
// The bar must never wait: a second thread notices a main thread that has not ticked for two seconds.
void watchMainThread(){
    void *warmup[1];backtrace(warmup,1);  // loads the unwinder before it is needed inside the signal handler
    std::signal(SIGUSR2,stack);
    const auto main=pthread_self();heartbeat=now();
    auto tick=new QTimer(QCoreApplication::instance());tick->setInterval(250);
    QObject::connect(tick,&QTimer::timeout,[]{heartbeat=now();});tick->start();
    std::thread([main]{
        bool standing=false;qint64 since=0;
        for(;;){
            std::this_thread::sleep_for(std::chrono::milliseconds(250));
            const auto silent=now()-heartbeat.load();
            if(!standing && silent>2000){standing=true;since=heartbeat.load();pthread_kill(main,SIGUSR2);}
            else if(standing && silent<500){standing=false;qWarning("Lumen Topbar stand %lld ms still.",static_cast<long long>(heartbeat.load()-since));}
        }
    }).detach();
}
}

int main(int argc,char **argv){
    QApplication app(argc,argv);app.setApplicationName("lumen-topbar");app.setApplicationDisplayName("Lumen Topbar");
    app.setDesktopFileName("lumen");app.setQuitOnLastWindowClosed(false);
    QCommandLineParser parser;parser.addHelpOption();parser.addOption({"apps","Startmenü öffnen"});parser.process(app);
    auto bus=QDBusConnection::connectToBus(QDBusConnection::SessionBus,"lumen-topbar-control");
    if(!bus.isConnected())return 1;
    const auto forwardApps=[&]{
        if(parser.isSet("apps"))bus.send(QDBusMessage::createMethodCall("org.lumen.Topbar","/Topbar","org.lumen.Topbar","ShowApps"));
    };
    if(bus.interface()->isServiceRegistered("org.lumen.Topbar")){
        forwardApps();
        return 0;
    }
    qmlRegisterType<AppMenu>("Lumen.Topbar",1,0,"AppMenu");
    PanelData data;Tray tray;
    if(!bus.registerObject("/Topbar",&data,QDBusConnection::ExportScriptableSlots|QDBusConnection::ExportScriptableSignals))return 1;
    QQmlEngine engine;engine.rootContext()->setContextProperty("panelData",&data);
    engine.rootContext()->setContextProperty("trayModel",&tray);
    QMap<QScreen*,QQuickWindow*> windows;
    const auto create=[&](QScreen *screen){
        QQmlComponent component(&engine,QUrl("qrc:/lumen/Topbar.qml"));
        auto object=component.create();auto window=qobject_cast<QQuickWindow*>(object);
        if(!window){qCritical("Lumen Topbar konnte nicht geladen werden.");for(const auto &error:component.errors())qWarning().noquote()<<error.toString();app.exit(1);return;}
        window->setScreen(screen);
        window->setPosition(screen->geometry().topLeft());
        // QML derives the panel height from the logical width of this output.
        window->setWidth(screen->geometry().width());
        auto layer=LayerShellQt::Window::get(window);layer->setScreen(screen);
        // KWin reads the window type from the scope. A dock is left alone by the window keys; any other type is closed by Alt+F4.
        layer->setScope("dock");
        layer->setAnchors(LayerShellQt::Window::Anchors(LayerShellQt::Window::AnchorTop)|LayerShellQt::Window::AnchorLeft|LayerShellQt::Window::AnchorRight);
        layer->setLayer(LayerShellQt::Window::LayerTop);layer->setExclusiveZone(window->property("barSize").toInt());
        layer->setKeyboardInteractivity(LayerShellQt::Window::KeyboardInteractivityOnDemand);layer->setActivateOnShow(false);
        windows.insert(screen,window);window->setProperty("ready",true);
        QObject::connect(screen,&QScreen::geometryChanged,window,[window](const QRect &r){window->setWidth(r.width());});
    };
    for(auto screen:app.screens())create(screen);
    QObject::connect(&app,&QGuiApplication::screenAdded,&app,create);
    QObject::connect(&app,&QGuiApplication::screenRemoved,&app,[&](QScreen *screen){if(auto window=windows.take(screen)){window->close();window->deleteLater();}});
    if(windows.isEmpty())return 1;
    AudioIndicator indicator(engine);
    if(!bus.registerObject("/AudioIndicator",&indicator,QDBusConnection::ExportScriptableSlots))return 1;
    // Type=dbus announces readiness to shortcut launchers as soon as this name is owned.
    if(!bus.registerService("org.lumen.Topbar")){forwardApps();return 1;}
    VolumeKeys volumeKeys;
    QObject::connect(&volumeKeys, &VolumeKeys::mediaPressed, &data, [&data](const QString &method) {
        data.mediaAction(data.currentPlayer(), method);
    });
    bus.registerObject("/SoundKeys", &volumeKeys, QDBusConnection::ExportScriptableSlots);
    if(parser.isSet("apps"))QTimer::singleShot(0,&data,&PanelData::ShowApps);
    watchMainThread();
    return app.exec();
}
