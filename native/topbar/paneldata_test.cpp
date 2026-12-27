// SPDX-License-Identifier: MIT
#include "paneldata.h"
#include <QElapsedTimer>
#include <QApplication>
#include <QPalette>
#include <QFile>
#include <QTemporaryDir>
#include <QTest>
#include <QSettings>
#include <QSignalSpy>
#include <QJsonDocument>
#include <QJsonObject>
#include <QDBusConnection>
#include <QDBusMessage>

class TestPlayer:public QObject {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface","org.mpris.MediaPlayer2.Player")
    Q_PROPERTY(QString PlaybackStatus READ status)
    Q_PROPERTY(QVariantMap Metadata READ metadata)
    Q_PROPERTY(bool CanControl READ yes)
    Q_PROPERTY(bool CanPlay READ yes)
    Q_PROPERTY(bool CanPause READ yes)
    Q_PROPERTY(bool CanSeek READ seekable)
    Q_PROPERTY(bool CanGoNext READ no)
    Q_PROPERTY(bool CanGoPrevious READ yes)
public:
    bool playing=false,malformed=false,seek=false;int calls=0; qlonglong offset=0;
    bool seekable() const{return seek;}
    QString status() const{return playing?"Playing":"Paused";}
    QVariantMap metadata() const{return {{"xesam:title","Test track"},{"xesam:artist",malformed?QVariant(QVariantList{"invalid artist array"}):QVariant(QStringList{"Test artist"})}};}
    bool yes() const{return true;}bool no() const{return false;}
public slots:
    void PlayPause(){playing=!playing;++calls;}
    void Next(){++calls;}
    void Seek(qlonglong delta){offset=delta;++calls;}
    void Previous(){++calls;}
};

class DataTest:public QObject {
    Q_OBJECT
    QTemporaryDir settingsDirectory;
private slots:
    void initTestCase(){QVERIFY(settingsDirectory.isValid());QSettings::setPath(QSettings::NativeFormat,QSettings::UserScope,settingsDirectory.path());qputenv("LUMEN_DATA",settingsDirectory.filePath("state").toUtf8());}
    void pinsPersistAndPreserveUnrelatedSettings(){
        QSettings settings("Lumen","Assistant");settings.setValue("topbar/layout","classic");settings.remove("topbar/pinnedApps");settings.sync();
        PanelData data;QVERIFY(data.pinnedApps().contains("lumen.desktop"));QSignalSpy changed(&data,&PanelData::pinnedAppsChanged);
        data.setPinnedApps({"org.kde.kate.desktop","org.kde.kate.desktop","lumen.desktop"});
        QCOMPARE(data.pinnedApps(),QStringList({"org.kde.kate.desktop","lumen.desktop"}));QCOMPARE(changed.count(),1);
        PanelData other;QCOMPARE(other.pinnedApps(),data.pinnedApps());
        data.setPinnedApps({QString("bad\nentry")});QCOMPARE(changed.count(),1);
        data.setPinnedApps({});QVERIFY(data.pinnedApps().isEmpty());QCOMPARE(changed.count(),2);
        settings.sync();QCOMPARE(settings.value("topbar/layout").toString(),QString("classic"));settings.remove("topbar/pinnedApps");settings.sync();
    }
    void applicationProgressTracksOnlyVisibleJobsAndLivingSenders(){
        DesktopProgress progress;
        const QString producer="progress-fixture";
        {
            auto sender=QDBusConnection::connectToBus(QDBusConnection::SessionBus,producer);
            QVERIFY(sender.isConnected());
            auto publish=[&](const QVariantMap &values){
                auto msg=QDBusMessage::createSignal("/LauncherEntry","com.canonical.Unity.LauncherEntry","Update");
                msg<<QStringLiteral("application://qa-browser.desktop")<<values;
                return sender.send(msg);
            };
            QVERIFY(publish({{"progress",0.1}}));
            QVERIFY(publish({{"progress-visible",true},{"progress",0.42}}));
            QTRY_COMPARE(progress.entries().size(),1);
            QCOMPARE(progress.entries().first().toMap().value("app").toString(),"qa-browser");
            QCOMPARE(progress.entries().first().toMap().value("percent").toInt(),42);
            QVERIFY(publish({{"progress",0.75}}));
            QTRY_COMPARE(progress.entries().first().toMap().value("percent").toInt(),75);
            QVERIFY(publish({{"progress-visible",false}}));
            QTRY_VERIFY(progress.entries().isEmpty());
            QVERIFY(publish({{"progress-visible",true}}));
            QTRY_COMPARE(progress.entries().size(),1);
            QCOMPARE(progress.entries().first().toMap().value("percent").toInt(),-1);
        }
        QDBusConnection::disconnectFromBus(producer);
        QTRY_VERIFY(progress.entries().isEmpty());
    }
    void keyboardAndMenuSharePlayerSelection(){
        const QString music="org.mpris.MediaPlayer2.musicTest", video="org.mpris.MediaPlayer2.videoTest";
        auto musicBus=QDBusConnection::connectToBus(QDBusConnection::SessionBus,"test-music");
        auto videoBus=QDBusConnection::connectToBus(QDBusConnection::SessionBus,"test-video");
        TestPlayer first,second;first.playing=true;second.seek=true;
        const auto flags=QDBusConnection::ExportAllSlots|QDBusConnection::ExportAllProperties;
        const QString path="/org/mpris/MediaPlayer2";
        QVERIFY(musicBus.registerObject(path,&first,flags));QVERIFY(musicBus.registerService(music));
        QVERIFY(videoBus.registerObject(path,&second,flags));QVERIFY(videoBus.registerService(video));
        PanelData data;
        QTRY_COMPARE(data.players().size(),2);QCOMPARE(data.currentPlayer(),music);
        data.mediaAction(data.currentPlayer(),"SeekForward");QTest::qWait(40);QCOMPARE(first.calls,0);QCOMPARE(second.calls,0);
        data.selectPlayer(video);QCOMPARE(data.currentPlayer(),video);
        data.mediaAction(data.currentPlayer(),"SeekBackward");QTRY_COMPARE(second.offset,-5000000);
        data.mediaAction(data.currentPlayer(),"SeekForward");QTRY_COMPARE(second.offset,5000000);
        videoBus.unregisterObject(path);QVERIFY(videoBus.unregisterService(video));QTRY_COMPARE(data.currentPlayer(),music);
        musicBus.unregisterObject(path);QVERIFY(musicBus.unregisterService(music));QTRY_VERIFY(data.currentPlayer().isEmpty());
    }
    void mediaUsesLivePlayersAndTheirCapabilities(){
        auto bus=QDBusConnection::connectToBus(QDBusConnection::SessionBus,"test-mpris-player");TestPlayer player;
        const QString service="org.mpris.MediaPlayer2.lumenTest";
        QVERIFY(bus.registerService(service));
        QVERIFY(bus.registerObject("/org/mpris/MediaPlayer2",&player,QDBusConnection::ExportAllSlots|QDBusConnection::ExportAllProperties));
        PanelData data;QTRY_COMPARE_WITH_TIMEOUT(data.players().size(),1,2000);
        QCOMPARE(data.players()[0].toMap()["title"].toString(),QString("Test track"));
        QCOMPARE(data.players()[0].toMap()["artist"].toString(),QString("Test artist"));
        player.malformed=true;
        data.mediaPropertiesChanged("org.mpris.MediaPlayer2.Player",{{"Position",1}},{});
        QTest::qWait(80);
        QCOMPARE(data.players()[0].toMap()["artist"].toString(),QString("Test artist"));
        data.mediaPropertiesChanged("org.mpris.MediaPlayer2.Player",{},{"Metadata"});
        QTRY_VERIFY_WITH_TIMEOUT(data.players()[0].toMap()["artist"].toString().isEmpty(),1000);
        data.mediaAction(service,"Next");data.mediaAction("org.mpris.MediaPlayer2.unknown","PlayPause");QTest::qWait(30);QCOMPARE(player.calls,0);
        data.mediaAction(service,"PlayPause");QTRY_COMPARE(player.calls,1);QTRY_VERIFY(data.players()[0].toMap()["playing"].toBool());
        player.playing=false;
        auto signal=QDBusMessage::createSignal("/org/mpris/MediaPlayer2","org.freedesktop.DBus.Properties","PropertiesChanged");
        signal.setArguments({"org.mpris.MediaPlayer2.Player",QVariantMap{{"PlaybackStatus","Paused"}},QStringList{}});QVERIFY(bus.send(signal));
        QTRY_VERIFY_WITH_TIMEOUT(!data.players()[0].toMap()["playing"].toBool(),1000);
        bus.unregisterObject("/org/mpris/MediaPlayer2");bus.unregisterService(service);QTRY_VERIFY_WITH_TIMEOUT(data.players().isEmpty(),1000);
    }
    void layoutsFollowAtomicSettingsWrites(){
        QFile helper(settingsDirectory.filePath("lumen-panel"));QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write("#!/bin/sh\nprintf '%s' '{\"version\":1,\"apps\":[],\"palette\":null}'\n");helper.close();
        QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        const auto previous=qgetenv("LUMEN_BIN_DIR");qputenv("LUMEN_BIN_DIR",settingsDirectory.path().toUtf8());
        QSettings settings("Lumen","Assistant");settings.clear();settings.sync();
        PanelData data;QCOMPARE(data.layout(),QString("classic"));
        for(const auto &layout:{"band","deck","context","classic","invalid"}){
            settings.setValue("topbar/layout",layout);settings.sync();
            QTRY_COMPARE_WITH_TIMEOUT(data.layout(),QString(layout==QString("invalid")?"classic":layout),1000);
        }
        settings.clear();settings.sync();
        QSignalSpy failed(&data,&PanelData::controlFailed);
        const auto first=data.ask(" ");const auto second=data.ask("Frage",{{"invalid",QString(17000,'x')}});
        QVERIFY(first!=second);QVERIFY(failed.isEmpty());
        QTRY_COMPARE(failed.size(),2);
        QCOMPARE(failed[0][0].toString(),first);QCOMPARE(failed[1][0].toString(),second);
        if(previous.isNull())qunsetenv("LUMEN_BIN_DIR");else qputenv("LUMEN_BIN_DIR",previous);
    }
    void aLongQuestionReachesTheConversation(){
        QTemporaryDir directory;QVERIFY(directory.isValid());
        QFile helper(directory.filePath("lumen-panel"));QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write("#!/bin/sh\nif [ \"$1\" = --conversation ]; then exec cat > \"$0.asked\"; fi\nprintf '%s' '{\"version\":1,\"apps\":[],\"palette\":null}'\n");helper.close();
        QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        const auto previous=qgetenv("LUMEN_BIN_DIR");qputenv("LUMEN_BIN_DIR",directory.path().toUtf8());
        PanelData data;const QString words(200000,'x');
        data.ask(words);
        QFile asked(directory.filePath("lumen-panel.asked"));
        QTRY_VERIFY(asked.size()>words.size());
        if(previous.isNull())qunsetenv("LUMEN_BIN_DIR");else qputenv("LUMEN_BIN_DIR",previous);
    }
    void systemThemeClearsTheExplicitLumenPalette(){
        QTemporaryDir directory;QVERIFY(directory.isValid());
        QFile helper(directory.filePath("lumen-panel"));QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write("#!/bin/sh\nprintf '%s' '{\"version\":1,\"apps\":[],\"palette\":null,\"language\":\"en\"}'\n");helper.close();
        QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        const auto previous=qgetenv("LUMEN_BIN_DIR");qputenv("LUMEN_BIN_DIR",directory.path().toUtf8());
        const auto original=QApplication::palette();auto explicitColors=original;explicitColors.setColor(QPalette::Window,Qt::red);QApplication::setPalette(explicitColors);
        PanelData data;QTRY_COMPARE(data.snapshot()["language"].toString(),QString("en"));
        QVERIFY(QApplication::palette().color(QPalette::Window)!=Qt::red);
        QCOMPARE(data.snapshot()["palette"].toMap()["window"].toString(),QApplication::palette().color(QPalette::Window).name());
        QApplication::setPalette(original);
        if(previous.isNull())qunsetenv("LUMEN_BIN_DIR");else qputenv("LUMEN_BIN_DIR",previous);
    }
    void menuReadsCoalescesRecoversAndDiscardsInvalidatedReplies(){
        QTemporaryDir directory;
        QFile helper(directory.filePath("panel"));
        QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write(R"SH(#!/bin/sh
echo '{"ready":1,"language":"de"}'
while read -r topic; do
    [ "$topic" = recent ] || exit 1
    sleep .04
    echo '{"topic":"recent","details":{"items":[]},"error":""}'
done
)SH");
        helper.close();
        QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        MenuReads reader;
        QSignalSpy results(&reader,&MenuReads::detailsReady), retries(&reader,&MenuReads::retry);
        reader.start(helper.fileName());
        // Poll for the handshake without issuing a second request at the end of a QTRY macro.
        auto requestReady=[&]{
            QElapsedTimer timer;timer.start();
            while(!reader.request("recent","de") && timer.elapsed()<1000)QTest::qWait(2);
            return timer.elapsed()<1000;
        };
        QVERIFY(requestReady());
        QVERIFY(reader.request("recent","de"));
        QVERIFY(!reader.request("activity","en"));
        QVERIFY(!reader.request("focus:start","de"));
        QTRY_COMPARE(results.size(),1);
        QVERIFY(reader.request("activity","de"));
        QTRY_COMPARE(retries.size(),1);
        QCOMPARE(retries.first().first().toString(),QString("activity"));
        reader.start(helper.fileName());
        QVERIFY(requestReady());
        QCOMPARE(reader.invalidate(),QSet<QString>({"recent"}));
        QTest::qWait(100);
        QCOMPARE(results.size(),1);
        QCOMPARE(retries.size(),1);
    }
    void stopDuringOutstandingRead(){
        QTemporaryDir directory;QVERIFY(directory.isValid());
        QFile helper(directory.filePath("lumen-panel"));QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write("#!/bin/sh\nexec sleep 30\n");helper.close();
        QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        const auto previous=qgetenv("LUMEN_BIN_DIR");qputenv("LUMEN_BIN_DIR",directory.path().toUtf8());
        auto data=new PanelData;data->refresh();QTest::qWait(100);
        QTest::failOnWarning(QRegularExpression(".*QProcess.*Destroyed.*"));
        QElapsedTimer elapsed;elapsed.start();delete data;
        QVERIFY(elapsed.elapsed()<1500);
        auto controlling=new PanelData;controlling->control("volume",50);QTest::qWait(100);
        QVERIFY(controlling->controlBusy());elapsed.restart();delete controlling;QVERIFY(elapsed.elapsed()<1500);
        if(previous.isNull())qunsetenv("LUMEN_BIN_DIR");else qputenv("LUMEN_BIN_DIR",previous);
    }
    void programsStartInTheirOwnProcessThroughKstart(){
        QTemporaryDir directory;QVERIFY(directory.isValid());
        QFile kstart(directory.filePath("kstart"));QVERIFY(kstart.open(QIODevice::WriteOnly));
        kstart.write(QString("#!/bin/sh\nprintf '%s\\n' \"$@\" > '%1'\n").arg(directory.filePath("called")).toUtf8());kstart.close();
        kstart.setPermissions(kstart.permissions()|QFileDevice::ExeOwner);
        const auto path=qgetenv("PATH");qputenv("PATH",directory.path().toUtf8()+":"+path);
        PanelData data;
        for(const auto &bad:{QString("../steam"),QString("steam desktop"),QString(),QString("a/b.desktop")})QVERIFY2(!data.launchDesktop(bad),qPrintable(bad));
        QVERIFY(data.launchDesktop("steam.desktop"));
        QTRY_VERIFY(QFile::exists(directory.filePath("called")));
        QFile called(directory.filePath("called"));QVERIFY(called.open(QIODevice::ReadOnly));
        QCOMPARE(QString::fromUtf8(called.readAll()),QString("--application\nsteam\n"));
        qputenv("PATH",path);
    }
    void systemTopicsKeepTheirOwnDataAndRejectWrongReplies(){
        QTemporaryDir directory;QVERIFY(directory.isValid());
        QFile helper(directory.filePath("lumen-panel"));QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write("#!/bin/sh\ncase \"$*\" in\n"
            "'--system-topic network') printf '%s' '{\"topic\":\"network\",\"details\":{\"available\":true},\"error\":\"\"}';;\n"
            "'--system-topic audio --system-action') cat > \"$(dirname \"$0\")/action.json\"; printf '%s' '{\"topic\":\"audio\",\"details\":{\"available\":true},\"error\":\"\"}';;\n"
            "'--system-topic recent') printf '%s' '{\"topic\":\"network\",\"details\":{},\"error\":\"\"}';;\n"
            "*) printf '%s' '{\"version\":1,\"apps\":[],\"palette\":null}';;\nesac\n");helper.close();
        QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        const auto previous=qgetenv("LUMEN_BIN_DIR");qputenv("LUMEN_BIN_DIR",directory.path().toUtf8());
        PanelData data;data.inspect("network");QTRY_VERIFY(data.details()["network"].toMap()["available"].toBool());
        QTRY_VERIFY(!data.controlBusy());
        data.systemAction("audio","volume:input","9",42);
        QTRY_VERIFY(data.details()["audio"].toMap()["available"].toBool());
        QVERIFY(data.details()["network"].toMap()["available"].toBool());
        QFile request(directory.filePath("action.json"));QVERIFY(request.open(QIODevice::ReadOnly));
        const auto json=QJsonDocument::fromJson(request.readAll()).object();
        QCOMPARE(json["action"].toString(),QString("volume:input"));QCOMPARE(json["target"].toString(),QString("9"));QCOMPARE(json["value"].toInt(),42);
        QSignalSpy failed(&data,&PanelData::controlFailed);QTRY_VERIFY(!data.controlBusy());data.inspect("recent");
        QTRY_COMPARE(failed.size(),1);QVERIFY(data.details()["audio"].toMap()["available"].toBool());
        if(previous.isNull())qunsetenv("LUMEN_BIN_DIR");else qputenv("LUMEN_BIN_DIR",previous);
    }
    void concurrentMenuReadsLeaveControlsReadyAndCannotOverwriteAnAction(){
        QTemporaryDir directory;QVERIFY(directory.isValid());
        QFile helper(directory.filePath("lumen-panel"));QVERIFY(helper.open(QIODevice::WriteOnly));
        helper.write("#!/bin/sh\ncd \"$(dirname \"$0\")\"\n"
            "if [ \"$1\" = --system-topic ]; then\n"
            " echo \"$*\" >> calls\n"
            " if [ \"$3\" = --system-action ]; then cat >/dev/null; state=changed; sleep .04;\n"
            " else state=initial; sleep .15; fi\n"
            " printf '{\"topic\":\"%s\",\"details\":{\"state\":\"%s\"},\"error\":\"\"}' \"$2\" \"$state\"\n"
            "else echo '{\"version\":1,\"apps\":[]}'; fi\n");
        helper.close();QVERIFY(helper.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ExeOwner));
        const auto previous=qgetenv("LUMEN_BIN_DIR");qputenv("LUMEN_BIN_DIR",directory.path().toUtf8());
        PanelData data;
        if(previous.isNull())qunsetenv("LUMEN_BIN_DIR");else qputenv("LUMEN_BIN_DIR",previous);
        QSignalSpy failures(&data,&PanelData::controlFailed);
        data.inspect("audio");data.inspect("network");data.inspect("audio");QVERIFY(!data.controlBusy());
        QTRY_COMPARE(data.details().size(),2);
        data.inspect("audio");
        QFile calls(directory.filePath("calls"));QVERIFY(calls.open(QIODevice::ReadOnly));
        QCOMPARE(calls.readAll().count("--system-topic audio\n"),1);
        data.inspect("activity");QVERIFY(!data.controlBusy());
        data.systemAction("activity","focus:start");QVERIFY(data.controlBusy());
        data.inspect("recent");
        QTRY_COMPARE(data.details().value("activity").toMap().value("state").toString(),QString("changed"));
        QTRY_VERIFY(data.details().contains("recent"));QVERIFY(!data.controlBusy());
        QCOMPARE(data.details().value("activity").toMap().value("state").toString(),QString("changed"));
        QCOMPARE(failures.count(),0);
    }
};
QTEST_MAIN(DataTest)
#include "paneldata_test.moc"
