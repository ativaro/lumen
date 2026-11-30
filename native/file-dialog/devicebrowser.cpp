#include "devicebrowser.h"
#include "filepicker.h"
#include "deviceoperator.h"
#include "collectionurl.h"
#include <KDirLister>
#include <KDirOperator>
#include <KFileItem>
#include <KIO/Job>
#include <KIO/OpenUrlJob>
#include <KIO/TransferJob>
#include "deviceproperties.h"
#include <QAbstractItemView>
#include <QAction>
#include <QApplication>
#include <QDialog>
#include <QFileDialog>
#include <QFileInfo>
#include <KIO/ListJob>
#include <QMessageBox>
#include <QHBoxLayout>
#include <QLabel>
#include <QLineEdit>
#include <QMap>
#include <QProgressDialog>
#include <QPushButton>
#include <QSaveFile>
#include <QDir>
#include <QStandardPaths>
#include <memory>
#include <QTimer>
#include <QToolButton>

namespace {
class DeviceWindow final : public QDialog {
public:
    DeviceWindow(const QUrl &location, const QList<QUrl> &selection, bool inspect) {
        setAttribute(Qt::WA_DeleteOnClose);
        setWindowTitle(deviceLabel("Geräte · Lumen Files", "Devices · Lumen Files"));
        resize(740, 490);
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(24, 24, 24, 24);
        layout->setSpacing(12);
        auto *heading = new QLabel(deviceLabel("Gerätedateien", "Device files"), this);
        auto font = heading->font();
        font.setPointSizeF(font.pointSizeF() * 1.5);
        font.setWeight(QFont::Medium);
        heading->setFont(font);
        layout->addWidget(heading);
        const bool resolve = location.scheme() == "kdeconnect" && !location.host().isEmpty() &&
                             !location.path().split('/', Qt::SkipEmptyParts).isEmpty();
        browser = new DeviceOperator(resolve ? QUrl("kdeconnect:/") : location, this);
        browser->setMode(KFile::Files | KFile::Directory | KFile::ExistingOnly);
        browser->setSupportedSchemes(location.scheme() == "kdeconnect" ? QStringList{"kdeconnect", "file"}
                                                                       : QStringList{location.scheme()});
        auto *nav = new QHBoxLayout;
        auto navButton = [&](QAction *action) {
            auto *button = new QToolButton(this);
            button->setDefaultAction(action);
            nav->addWidget(button);
        };
        navButton(browser->action(KDirOperator::Back));
        navButton(browser->action(KDirOperator::Forward));
        auto *up = new QToolButton(this);
        up->setIcon(QIcon::fromTheme("go-up"));
        up->setToolTip(deviceLabel("Übergeordneter Ordner", "Parent folder"));
        up->setAccessibleName(up->toolTip());
        nav->addWidget(up);
        auto *address = new QLineEdit(this);
        address->setReadOnly(true);
        address->setAccessibleName(deviceLabel("Geräteadresse", "Device address"));
        nav->addWidget(address, 1);
        navButton(browser->action(KDirOperator::Reload));
        layout->addLayout(nav);
        layout->addWidget(browser, 1);
        status = new QLabel(this);
        status->setWordWrap(true);
        status->setTextFormat(Qt::PlainText);
        layout->addWidget(status);
        auto *bottom = new QHBoxLayout;
        auto *save = new QPushButton(deviceLabel("Kopie speichern …", "Save a copy…"), this);
        auto *info = new QPushButton(deviceLabel("Eigenschaften", "Properties"), this);
        for (auto *button : {save, info}) {
            button->setAutoDefault(false);
            button->setEnabled(false);
            bottom->addWidget(button);
        }
        bottom->addStretch();
        layout->addLayout(bottom);
        auto entered = [this,address,up](const QUrl &actual) {
            const auto url = browser->logical(actual);
            address->setText(url.toDisplayString(QUrl::RemovePassword));
            address->setCursorPosition(0);
            up->setEnabled(!url.matches(deviceParent(url), QUrl::StripTrailingSlash));
            loadError = false;
            status->setText(deviceLabel("Einträge werden geladen …", "Loading entries…"));
        };
        connect(up, &QToolButton::clicked, this, [this] { browser->cdUp(); });
        connect(browser, &KDirOperator::urlEntered, this, entered);
        browser->onError = [this](const QString &message) { loadError = true; status->setText(message); };
        browser->dirLister()->setAutoErrorHandlingEnabled(false);
        // A disconnected provider can leave the listing job pending. Keep
        // partial results and give the user a retry after inactivity.
        auto *idle = new QTimer(this);
        idle->setInterval(20000);
        idle->setSingleShot(true);
        auto *lister = browser->dirLister();
        connect(lister, &KDirLister::started, this, [idle] { idle->start(); });
        connect(lister, &KDirLister::itemsAdded, this, [idle] { if (idle->isActive()) idle->start(); });
        connect(lister, &KDirLister::completed, idle, &QTimer::stop);
        connect(lister, &KDirLister::canceled, idle, &QTimer::stop);
        connect(lister, &KDirLister::jobError, idle, &QTimer::stop);
        connect(idle, &QTimer::timeout, this, [this, lister] {
            lister->stop();
            browser->onError(deviceLabel("Das Gerät antwortet nicht. Versuche es mit Aktualisieren erneut.",
                                         "The device is not responding. Use Refresh to try again."));
        });
        entered(location);
        connect(browser, &KDirOperator::finishedLoading, this, [this, location, selection, inspect, initial=true]() mutable {
            if (initial && browser->logical(browser->url()).matches(location, QUrl::StripTrailingSlash)) {
                initial = false;
                QList<QUrl> physical;
                for (const auto &url : selection) physical << browser->physical(url);
                if (!physical.isEmpty()) {
                    browser->setCurrentItems(physical);
                    if (browser->selectedItems().size() != physical.size()) {
                        status->setText(deviceLabel("Der angeforderte Eintrag ist nicht mehr verfügbar.",
                                                    "The requested item is no longer available."));
                        return;
                    }
                }
                if (inspect) {
                    if (physical.isEmpty()) {
                        auto root = browser->dirLister()->rootItem();
                        if (root.isNull()) root = KFileItem(browser->url(), QStringLiteral("inode/directory"), S_IFDIR);
                        showDeviceProperties(browser, {root}, true);
                    } else {
                        showDeviceProperties(browser, browser->selectedItems());
                    }
                }
            }
            if (loadError) return;
            const int count = browser->dirLister()->items().size();
            status->setText(count ? deviceLabel("Einträge: %1", "Items: %1").arg(count)
                                  : deviceLabel("Dieser Ordner ist leer.", "This folder is empty."));
        });
        connect(browser->dirLister(), &KDirLister::jobError, this, [this](KIO::Job *job) {
            browser->onError(job->errorString());
        });
        connect(browser, &KDirOperator::fileSelected, this, [this](const KFileItem &item) {
            if (item.isNull() || item.isDir() || !accessible(item.url())) return;
            auto *job = new KIO::OpenUrlJob(item.url(), this);
            job->setRunExecutables(false);
            connect(job, &KJob::result, this, [this](KJob *done) {
                if (done->error()) status->setText(done->errorString());
            });
            job->start();
        });
        connect(save, &QPushButton::clicked, this, [this] {
            const auto items = browser->selectedItems();
            if (items.size() != 1 || items.first().isDir()) return;
            const auto item = items.first();
            if (!accessible(item.url())) return;
            const auto downloads = QStandardPaths::writableLocation(QStandardPaths::DownloadLocation);
            auto *dialog = new QFileDialog(this);
            dialog->setOption(QFileDialog::DontUseNativeDialog);
            dialog->setAttribute(Qt::WA_DeleteOnClose);
            dialog->setWindowTitle(deviceLabel("Kopie speichern", "Save a copy"));
            dialog->setAcceptMode(QFileDialog::AcceptSave);
            dialog->setFileMode(QFileDialog::AnyFile);
            dialog->setDirectory(downloads);
            dialog->selectFile(QFileInfo(item.name()).fileName());
            lumen_prepare_file_dialog(dialog);
            connect(dialog, &QFileDialog::accepted, this, [this, dialog, source = item.url()] {
                const auto urls = dialog->selectedUrls();
                if (urls.size() == 1 && urls.front().isLocalFile() && accessible(source))
                    saveCopy(source, urls.front().toLocalFile());
            });
            dialog->open();
        });
        auto *properties = browser->action(KDirOperator::Properties);
        disconnect(properties, &QAction::triggered, browser, nullptr);
        // The menu action owns Alt+Return. Register it on the view as well,
        // so the same shortcut works while the context menu is closed.
        properties->setShortcutContext(Qt::WidgetWithChildrenShortcut);
        browser->addAction(properties);
        connect(properties, &QAction::triggered, this, [this] {
            showDeviceProperties(browser, browser->selectedItems());
        });
        connect(info, &QPushButton::clicked, properties, &QAction::trigger);
        connect(browser, &KDirOperator::viewChanged, this, [this,save,info](QAbstractItemView *view) {
            auto update = [this,save,info] {
                const auto selected = browser->selectedItems();
                save->setEnabled(selected.size() == 1 && !selected.first().isDir());
                info->setEnabled(!selected.isEmpty());
            };
            connect(view->selectionModel(), &QItemSelectionModel::selectionChanged, this, update);
            update();
        });
        browser->setViewMode(KFile::Detail);
        if (resolve) browser->setUrl(location, true);
        browser->view()->setFocus();
    }

private:
    bool accessible(const QUrl &url) {
        if (browser->allows(url)) return true;
        status->setText(deviceLabel("Dieser Eintrag ist im Gerätespeicher nicht verfügbar.", "This item is unavailable in device storage."));
        return false;
    }

    void saveCopy(const QUrl &source, const QString &target) {
        auto output = std::make_shared<QSaveFile>(target);
        if (!output->open(QIODevice::WriteOnly)) {
            status->setText(output->errorString());
            return;
        }
        auto *job = KIO::get(source, KIO::NoReload, KIO::HideProgressInfo);
        auto *progress = new QProgressDialog(deviceLabel("Kopie wird gespeichert …", "Saving copy…"),
                                            deviceLabel("Abbrechen", "Cancel"), 0, 100, this);
        progress->setWindowModality(Qt::WindowModal);
        progress->setAutoClose(false);
        progress->setAutoReset(false);
        progress->setValue(0);
        connect(progress, &QProgressDialog::canceled, job, [job] { job->kill(KJob::EmitResult); });
        connect(this, &QObject::destroyed, job, [job] { job->kill(KJob::EmitResult); });
        connect(job, &KJob::percentChanged, progress, [progress](KJob *, unsigned long value) {
            progress->setValue(static_cast<int>(value));
        });
        connect(job, &KIO::TransferJob::data, job, [output, job](KIO::Job *, const QByteArray &bytes) {
            if (output->write(bytes) != bytes.size()) job->kill(KJob::EmitResult);
        });
        connect(job, &KJob::result, this, [this, progress, output](KJob *finished) {
            progress->deleteLater();
            if (output->error() != QFileDevice::NoError) status->setText(output->errorString());
            else if (finished->error() == KJob::KilledJobError) status->setText(deviceLabel("Kopie abgebrochen.", "Copy canceled."));
            else if (finished->error()) status->setText(finished->errorString());
            else if (!output->commit()) status->setText(output->errorString());
            else status->setText(deviceLabel("Kopie gespeichert.", "Copy saved."));
        });
    }

    bool loadError = false;
    DeviceOperator *browser;
    QLabel *status;
};
}

bool isDeviceLocation(const QUrl &url) {
    const QString scheme = url.scheme();
    if (!(scheme == "afc" || scheme == "mtp" || scheme == "kdeconnect" || scheme == "bluetooth" ||
          (scheme == "smb" && url.authority().isEmpty())) || !url.isValid() ||
        !url.userInfo().isEmpty() || url.port() != -1 || url.authority().contains('@')) return false;
    QUrl path(url);
    path.setAuthority({});
    return validCollectionPath(path);
}

int browseDevices(const QString &action, const QList<QUrl> &input) {
    auto urls = input;
    if (urls.isEmpty() || !std::all_of(urls.begin(), urls.end(), isDeviceLocation)) return 2;
    if (action != "items" && action != "folders" && action != "properties") return 2;
    // remote:/ bookmark tails can use the displayed device name instead of a
    // protocol authority. Resolve them against the actual paired-device list.
    const auto alias = [](const QUrl &url) {
        return url.scheme() == "kdeconnect" && url.host().isEmpty() && !url.path().split('/', Qt::SkipEmptyParts).isEmpty();
    };
    if (std::any_of(urls.begin(), urls.end(), alias)) {
        QMultiMap<QString, QUrl> devices;
        auto *job = KIO::listDir(QUrl("kdeconnect:/"), KIO::HideProgressInfo);
        QObject::connect(job, &KIO::ListJob::entries, job, [&](KIO::Job *, const KIO::UDSEntryList &entries) {
            for (const auto &entry : entries) {
                const QUrl target(entry.stringValue(KIO::UDSEntry::UDS_URL), QUrl::StrictMode);
                if (target.scheme() != "kdeconnect" || target.host().isEmpty() || !isDeviceLocation(target)) continue;
                const auto name = entry.stringValue(KIO::UDSEntry::UDS_NAME);
                devices.insert(name, target);
                if (name != target.host()) devices.insert(target.host(), target);
            }
        });
        QTimer::singleShot(8000, job, [job] { job->kill(KJob::EmitResult); });
        const bool listed = job->exec();
        for (auto &url : urls) {
            if (!alias(url)) continue;
            auto segments = url.path().split('/', Qt::SkipEmptyParts);
            const auto matches = devices.values(segments.takeFirst());
            if (!listed || matches.size() != 1) {
                QMessageBox::information(nullptr, "Lumen Files", deviceLabel("Das angeforderte Gerät ist nicht eindeutig erreichbar.",
                                                                      "The requested device could not be identified."));
                return 1;
            }
            url = matches.first();
            url.setPath("/" + segments.join('/'));
        }
    }
    QMap<QUrl, QList<QUrl>> groups;
    for (const auto &url : urls) {
        const auto parent = deviceParent(url);
        if (action != "folders" && !url.matches(parent, QUrl::StripTrailingSlash))
            groups[parent].append(url);
        else groups[url];
    }
    for (auto it = groups.cbegin(); it != groups.cend(); ++it)
        (new DeviceWindow(it.key(), it.value(), action == "properties"))->show();
    return qApp->exec();
}
