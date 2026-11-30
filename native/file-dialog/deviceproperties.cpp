#include "deviceproperties.h"
#include "deviceoperator.h"
#include "devicechecksum.h"
#include "devicefiletitle.h"
#include <KDirLister>
#include <KFileItemListProperties>
#include <KIO/SimpleJob>
#include <KPropertiesDialog>
#include <QApplication>
#include <QClipboard>
#include <QDialog>
#include <QDialogButtonBox>
#include <QFormLayout>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QMimeDatabase>
#include <QPushButton>
#include <QResizeEvent>
#include <QScreen>
#include <QVBoxLayout>
#include <limits>

namespace {
QLabel *valueLabel(const QString &text, QWidget *parent) {
    auto *label = new QLabel(parent);
    label->setTextFormat(Qt::PlainText);
    label->setText(text);
    label->setWordWrap(true);
    label->setTextInteractionFlags(Qt::TextSelectableByMouse | Qt::TextSelectableByKeyboard);
    return label;
}

QString typeName(const KFileItem &item) {
    const auto entry = item.entry();
    const auto display = entry.stringValue(KIO::UDSEntry::UDS_DISPLAY_TYPE);
    if (!display.isEmpty()) return display;
    if (item.isLink()) return deviceLabel("Verknüpfung", "Link");
    if (item.isDir()) return deviceLabel("Ordner", "Folder");
    QMimeDatabase database;
    const auto name = entry.stringValue(KIO::UDSEntry::UDS_MIME_TYPE);
    const auto mime = name.isEmpty() ? database.mimeTypeForFile(item.name(), QMimeDatabase::MatchExtension)
                                     : database.mimeTypeForName(name);
    return mime.isValid() && !mime.isDefault() ? mime.comment() : deviceLabel("Datei", "File");
}

QString selectionSize(const KFileItemList &items, const QLocale &locale) {
    qint64 total = 0;
    for (const auto &item : items) {
        const auto bytes = item.entry().numberValue(KIO::UDSEntry::UDS_SIZE, -1);
        if (item.isDir() || bytes < 0 || bytes > std::numeric_limits<qint64>::max() - total)
            return deviceLabel("Nicht verfügbar", "Unavailable");
        total += bytes;
    }
    return locale.formattedDataSize(total);
}

class DeviceProperties final : public QDialog {
public:
    DeviceProperties(DeviceOperator *owner, const KFileItemList &selected, bool currentFolder)
        : QDialog(owner->window()), browser(owner), items(selected), currentFolder(currentFolder) {
        setObjectName(QStringLiteral("lumenDeviceProperties"));
        setAttribute(Qt::WA_DeleteOnClose);
        setWindowTitle(deviceLabel("Eigenschaften · Lumen Files", "Properties · Lumen Files"));
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(24, 24, 24, 24);
        layout->setSpacing(16);
        const bool single = items.size() == 1;
        const auto first = items.constFirst();
        for (const auto &item : items) addresses << browser->logical(item.url());
        const auto heading = single ? first.text() : deviceLabel("%1 Einträge", "%1 items").arg(items.size());
        const auto fullName = heading.isEmpty() ? addresses.first().toDisplayString() : heading;
        layout->addWidget(new DeviceFileTitle(fullName, this));

        form = new QFormLayout;
        form->setRowWrapPolicy(QFormLayout::WrapLongRows);
        form->setVerticalSpacing(10);
        auto field = [&](const QString &key, const QString &value) {
            form->addRow(key, valueLabel(value, this));
        };
        if (single) {
            const auto entry = first.entry();
            field(deviceLabel("Typ", "Type"), typeName(first));
            for (const auto &[key, caption] : {std::pair{KIO::UDSEntry::UDS_MODIFICATION_TIME, deviceLabel("Geändert", "Modified")},
                                                std::pair{KIO::UDSEntry::UDS_CREATION_TIME, deviceLabel("Erstellt", "Created")}}) {
                if (entry.contains(key)) field(caption, locale().toString(QDateTime::fromSecsSinceEpoch(entry.numberValue(key)).toLocalTime(), QLocale::ShortFormat));
            }
            if (entry.contains(KIO::UDSEntry::UDS_ACCESS))
                field(deviceLabel("Zugriffsrechte", "Permissions"), first.permissionsString());
        }
        if (!single || !first.isDir()) field(deviceLabel("Größe", "Size"), selectionSize(items, locale()));

        auto *copy = new QPushButton(QIcon::fromTheme("edit-copy"), single ? deviceLabel("Adresse kopieren", "Copy address")
                                                                           : deviceLabel("Adressen kopieren", "Copy addresses"), this);
        QStringList encoded;
        for (const auto &url : addresses) encoded << url.toString(QUrl::FullyEncoded);
        if (single) {
            auto *address = new QLineEdit(addresses.first().toDisplayString(), this);
            address->setReadOnly(true);
            address->setCursorPosition(0);
            form->addRow(deviceLabel("Geräteadresse", "Device address"), address);
        } else {
            auto *list = new QListWidget(this);
            list->setAccessibleName(deviceLabel("Ausgewählte Geräteadressen", "Selected device addresses"));
            for (const auto &url : addresses) list->addItem(url.toDisplayString());
            form->addRow(list);
        }
        connect(copy, &QPushButton::clicked, this, [encoded] { QApplication::clipboard()->setText(encoded.join('\n')); });
        layout->addLayout(form);
        actions = new QBoxLayout(QBoxLayout::LeftToRight);
        actions->setSpacing(8);
        actions->addWidget(copy, 0, Qt::AlignLeft);
        if (single && first.isRegularFile() && !first.isLink() && first.isReadable()) {
            auto *checksum = new QPushButton(deviceLabel("Prüfsumme berechnen", "Calculate checksum"), this);
            connect(checksum, &QPushButton::clicked, this, [this, first] {
                if (available()) showDeviceChecksum(browser, first, this);
            });
            actions->addWidget(checksum, 0, Qt::AlignLeft);
        }
        actionWidth = actions->sizeHint().width() + 48;
        actions->addStretch();
        layout->addLayout(actions);
        layout->addStretch();

        message = valueLabel({}, this);
        message->hide();
        layout->addWidget(message);
        buttons = new QDialogButtonBox(QDialogButtonBox::Close, this);
        auto *more = buttons->addButton(deviceLabel("Weitere Eigenschaften …", "More properties…"), QDialogButtonBox::ActionRole);
        connect(more, &QPushButton::clicked, this, [this] {
            if (!available()) return;
            auto *details = new KPropertiesDialog(items, parentWidget());
            details->setAttribute(Qt::WA_DeleteOnClose);
            details->open();
            accept();
        });
        if (single && !currentFolder && first.name() == first.url().fileName() &&
            !(addresses.first().scheme() == "kdeconnect" && addresses.first().path().split('/', Qt::SkipEmptyParts).size() < 2) &&
            KFileItemListProperties(items).supportsMoving()) {
            auto *rename = buttons->addButton(deviceLabel("Umbenennen …", "Rename…"), QDialogButtonBox::ActionRole);
            connect(rename, &QPushButton::clicked, this, [this, rename, more] {
                rename->hide();
                more->hide();
                editName();
            });
        }
        connect(buttons, &QDialogButtonBox::rejected, this, &DeviceProperties::reject);
        layout->addWidget(buttons);
        buttons->button(QDialogButtonBox::Close)->setDefault(true);
        const auto area = screen()->availableGeometry();
        const int width = qMin(570, area.width() * 9 / 10);
        horizontalButtonWidth = buttons->sizeHint().width() + 48;
        updateButtons(width);
        resize(width, qMin(sizeHint().height(), area.height() * 9 / 10));
    }

    void reject() override { if (!saving) QDialog::reject(); }

protected:
    void resizeEvent(QResizeEvent *event) override {
        QDialog::resizeEvent(event);
        updateButtons(event->size().width());
    }

private:
    void updateButtons(int width) {
        actions->setDirection(width < actionWidth ? QBoxLayout::TopToBottom : QBoxLayout::LeftToRight);
        buttons->setOrientation(width < horizontalButtonWidth + 12 ? Qt::Vertical : Qt::Horizontal);
    }

    void editName() {
        const auto original = items.first().name();
        auto *name = new QLineEdit(original, this);
        form->addRow(deviceLabel("Neuer Name", "New name"), name);
        auto *apply = buttons->addButton(QDialogButtonBox::Save);
        apply->setEnabled(false);
        apply->setDefault(true);
        connect(name, &QLineEdit::textChanged, apply, [apply, original](const QString &text) {
            apply->setEnabled(!text.isEmpty() && text != original && text != "." && text != ".." &&
                              !text.contains('/') && !text.contains(QChar::Null));
        });
        connect(apply, &QPushButton::clicked, this, [this, name] { saveName(name); });
        name->setFocus();
        name->selectAll();
    }

    void saveName(QLineEdit *name) {
        if (!available()) return;
        const auto source = items.first().url();
        auto target = source.adjusted(QUrl::RemoveFilename);
        if (!browser->allows(target)) {
            showMessage(deviceLabel("Der Ordner ist nicht mehr verfügbar.", "The folder is no longer available."));
            return;
        }
        target.setPath(target.path() + name->text(), QUrl::DecodedMode);
        auto *job = KIO::rename(source, target, KIO::HideProgressInfo);
        saving = true;
        name->setEnabled(false);
        buttons->setEnabled(false);
        showMessage(deviceLabel("Name wird gespeichert …", "Saving name…"));
        connect(job, &KJob::result, this, [this, name](KJob *done) {
            saving = false;
            if (done->error()) {
                name->setEnabled(true);
                buttons->setEnabled(true);
                const bool conflict = done->error() == KIO::ERR_FILE_ALREADY_EXIST || done->error() == KIO::ERR_DIR_ALREADY_EXIST;
                showMessage(conflict ? deviceLabel("Der Name ist schon vergeben. Wähle einen anderen Namen.",
                                                   "This name is already in use. Choose another name.") : done->errorString());
            } else {
                browser->rereadDir();
                accept();
            }
        });
    }

    void showMessage(const QString &text) { message->setText(text); message->show(); }
    bool available() {
        for (qsizetype i = 0; i < items.size(); ++i) {
            const auto url = items[i].url();
            const auto listed = browser->dirLister()->findByUrl(url);
            const bool replaced = !currentFolder && (listed.isNull() ||
                listed.entry().numberValue(KIO::UDSEntry::UDS_INODE, -1) != items[i].entry().numberValue(KIO::UDSEntry::UDS_INODE, -1));
            if (replaced || !browser->allows(url) || browser->logical(url) != addresses[i]) {
                showMessage(deviceLabel("Der Eintrag ist nicht mehr verfügbar.", "This item is no longer available."));
                return false;
            }
        }
        return true;
    }
    DeviceOperator *browser;
    const KFileItemList items;
    QList<QUrl> addresses;
    const bool currentFolder;
    QFormLayout *form;
    QDialogButtonBox *buttons;
    QBoxLayout *actions;
    int actionWidth = 0;
    int horizontalButtonWidth = 0;
    QLabel *message;
    bool saving = false;
};
}

void showDeviceProperties(DeviceOperator *browser, const KFileItemList &items, bool currentFolder) {
    if (items.isEmpty()) return;
    for (const auto &item : items) {
        if (item.isNull() || !browser->allows(item.url())) {
            browser->onError(deviceLabel("Dieser Eintrag ist im Gerätespeicher nicht verfügbar.", "This item is unavailable in device storage."));
            return;
        }
    }
    (new DeviceProperties(browser, items, currentFolder))->open();
}
