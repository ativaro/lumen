#include "chooser.h"
#include "devicebrowser.h"
#include <KLocalizedString>
#include "manager.h"
#include "places.h"
#include <QApplication>
#include <QDBusConnectionInterface>
#include <QIcon>
#include <QLibraryInfo>
#include <QSettings>
#include <QTranslator>

int main(int argc, char **argv) {
    if (argc == 3 && QByteArray(argv[1]) == "--network-places") {
        QCoreApplication app(argc, argv);
        return listNetworkPlaces(app.arguments()[2]);
    }
    if (argc >= 4 && argc <= 260 && QByteArray(argv[1]) == "--list-place") {
        QCoreApplication app(argc, argv);
        return listDesktopPlace(QUrl(app.arguments()[2], QUrl::StrictMode), app.arguments()[3], app.arguments().mid(4), false);
    }
    if (argc >= 4 && argc <= 259 && QByteArray(argv[1]) == "--place-members") {
        QCoreApplication app(argc, argv);
        return listDesktopPlace(QUrl(app.arguments()[2], QUrl::StrictMode), {}, app.arguments().mid(3), true);
    }
    const QByteArray mode = argc > 1 ? QByteArray(argv[1]) : QByteArray();
    const bool device = mode == "--device-view" && argc >= 4 && argc <= 259;
    if (!device && argc != 2) return 2;
    if (mode == "--manager") {
        QCoreApplication app(argc, argv);
        FileManager manager;
        auto bus = QDBusConnection::sessionBus();
        if (!bus.registerObject("/org/freedesktop/FileManager1", &manager, QDBusConnection::ExportAllSlots))
            return 1;
        // Dolphin may still have an open window. Wait our turn without evicting it.
        auto reply = bus.interface()->registerService("org.freedesktop.FileManager1",
                                                      QDBusConnectionInterface::QueueService);
        if (!reply.isValid() || reply.value() == QDBusConnectionInterface::ServiceNotRegistered)
            return 1;
        return app.exec();
    }
    if (!device && mode != "--chooser")
        return 2;
    QCoreApplication::setAttribute(Qt::AA_DontUseNativeDialogs);
    QApplication app(argc, argv);
    app.setQuitOnLastWindowClosed(device);
    app.setQuitLockEnabled(
        false); // KIO jobs may release the last event-loop locker during a pending request.
    app.setApplicationDisplayName("Lumen Files");
    app.setDesktopFileName("lumen-files");
    app.setWindowIcon(QIcon::fromTheme("lumen-files"));
    const auto lang = QSettings("Lumen", "Assistant").value("uiLanguage", "system").toString();
    const QLocale locale(lang == "de" || lang == "en" ? QLocale(lang) : QLocale::system());
    QLocale::setDefault(locale);
    if (device) KLocalizedString::setLanguages({locale.name().section('_', 0, 0)});
    QTranslator translator;
    if (translator.load(locale, "qtbase", "_", QLibraryInfo::path(QLibraryInfo::TranslationsPath)))
        app.installTranslator(&translator);
    applyFilesTheme();
    if (device) {
        QList<QUrl> urls;
        for (const auto &arg : app.arguments().mid(3)) urls << QUrl(arg, QUrl::StrictMode);
        return browseDevices(app.arguments()[2], urls);
    }
    Chooser chooser;
    auto bus = QDBusConnection::sessionBus();
    if (!bus.registerObject("/org/freedesktop/portal/desktop", &chooser, QDBusConnection::ExportAllSlots) ||
        !bus.registerService("org.freedesktop.impl.portal.desktop.lumen"))
        return 1;
    return app.exec();
}
