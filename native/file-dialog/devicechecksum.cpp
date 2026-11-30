#include "devicechecksum.h"
#include "deviceoperator.h"
#include "devicedigest.h"
#include "devicefiletitle.h"
#include <KDirLister>
#include <KIO/TransferJob>
#include <QAbstractTextDocumentLayout>
#include <QApplication>
#include <QClipboard>
#include <QComboBox>
#include <QDialog>
#include <QDialogButtonBox>
#include <QFormLayout>
#include <QFutureWatcher>
#include <QLabel>
#include <QLineEdit>
#include <QProgressBar>
#include <QPushButton>
#include <QScreen>
#include <QTextEdit>
#include <QVBoxLayout>
#include <QtConcurrentRun>
#include <algorithm>
#include <cmath>
#include <utility>

namespace {
class ChecksumDialog final : public QDialog {
public:
    ChecksumDialog(DeviceOperator *browser, KFileItem item, QWidget *parent)
        : QDialog(parent), browser(browser), item(std::move(item)), address(browser->logical(this->item.url())) {
        setAttribute(Qt::WA_DeleteOnClose);
        setWindowTitle(deviceLabel("Prüfsumme · Lumen Files", "Checksum · Lumen Files"));
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(24, 24, 24, 24);
        layout->setSpacing(12);
        setObjectName(QStringLiteral("lumenDeviceChecksum"));
        layout->addWidget(new DeviceFileTitle(this->item.text(), this));
        progress = new QProgressBar(this);
        progress->setAccessibleName(deviceLabel("Datei wird gelesen", "Reading file"));
        progress->setRange(0, 0);
        layout->addWidget(progress);
        auto *form = new QFormLayout;
        form->setRowWrapPolicy(QFormLayout::WrapLongRows);
        method = new QComboBox(this);
        for (const auto &format : deviceHashFormats)
            method->addItem(QString::fromLatin1(format.name), 2 * QCryptographicHash::hashLength(format.algorithm));
        form->addRow(deviceLabel("Verfahren", "Algorithm"), method);
        sum = new QTextEdit(this);
        sum->setReadOnly(true);
        sum->setTabChangesFocus(true);
        sum->setFixedHeight(sum->fontMetrics().lineSpacing() * 2 + 2 * sum->frameWidth() +
                            int(2 * sum->document()->documentMargin()));
        sum->setWordWrapMode(QTextOption::WrapAnywhere);
        sum->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        sum->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        connect(sum->document()->documentLayout(), &QAbstractTextDocumentLayout::documentSizeChanged,
                sum, [this](const QSizeF &size) {
            sum->setFixedHeight(int(std::ceil(size.height())) + sum->height() - sum->viewport()->height());
        });
        form->addRow(deviceLabel("Prüfsumme", "Checksum"), sum);
        expected = new QLineEdit(this);
        expected->setPlaceholderText(deviceLabel("Zum Vergleichen einfügen", "Paste to compare"));
        form->addRow(deviceLabel("Erwartete Prüfsumme", "Expected checksum"), expected);
        layout->addLayout(form);
        notice = new QLabel(deviceLabel("Datei wird gelesen …", "Reading file…"), this);
        notice->setTextFormat(Qt::PlainText);
        notice->setWordWrap(true);
        notice->setMinimumHeight(notice->fontMetrics().lineSpacing());
        layout->addWidget(notice);
        buttons = new QDialogButtonBox(QDialogButtonBox::Cancel, this);
        copy = buttons->addButton(deviceLabel("Prüfsumme kopieren", "Copy checksum"), QDialogButtonBox::ActionRole);
        copy->setEnabled(false);
        connect(copy, &QPushButton::clicked, this, [this] { QApplication::clipboard()->setText(sum->toPlainText()); });
        connect(buttons, &QDialogButtonBox::rejected, this, &QDialog::reject);
        connect(method, &QComboBox::currentIndexChanged, this, [this] { displayValue(); });
        connect(expected, &QLineEdit::textChanged, this, [this](const QString &text) {
            const auto input = text.trimmed();
            const int index = method->findData(int(input.size()));
            if (index >= 0 && hexInput(input)) method->setCurrentIndex(index);
            compare();
        });
        layout->addStretch();
        layout->addWidget(buttons);
        resize(qMin(570, parent->screen()->availableGeometry().width() * 9 / 10), sizeHint().height());
    }

    void start() {
        const auto url = item.url();
        if (url.isLocalFile()) {
            auto *watch = new QFutureWatcher<DeviceDigest>(this);
            connect(this, &QDialog::finished, watch, &QFutureWatcher<DeviceDigest>::cancel);
            connect(this, &QObject::destroyed, watch, &QFutureWatcher<DeviceDigest>::cancel);
            connect(watch, &QFutureWatcher<DeviceDigest>::progressValueChanged, this, [this](int n) {
                progress->setRange(0, 100);
                progress->setValue(n);
            });
            connect(watch, &QFutureWatcher<DeviceDigest>::finished, this, [this, watch] {
                if (!watch->isCanceled()) finish(watch->result());
            });
            watch->setFuture(QtConcurrent::run(hashMountedDeviceFile, browser->mountRoot(), url.toLocalFile(), item.entry()));
            return;
        }
        auto *job = KIO::get(url, KIO::Reload, KIO::HideProgressInfo);
        job->setRedirectionHandlingEnabled(false);
        connect(this, &QObject::destroyed, job, [job] { job->kill(); });
        connect(job, &KIO::TransferJob::redirection, this, [this, job] {
            job->kill();
            finish({{}, deviceFileChanged()});
        });
        connect(job, &KIO::TransferJob::data, this, [this](KIO::Job *, const QByteArray &data) {
            stream.addData(data);
            bytesRead += data.size();
        });
        connect(job, &KJob::percentChanged, this, [this](KJob *, unsigned long n) {
            progress->setRange(0, 100);
            progress->setValue(int(n));
        });
        connect(job, &KJob::result, this, [this](KJob *done) {
            const auto size = item.entry().numberValue(KIO::UDSEntry::UDS_SIZE, -1);
            if (done->error()) finish({{}, done->errorString()});
            else if (size >= 0 && size != bytesRead) finish({{}, deviceFileChanged()});
            else finish(stream.result());
        });
    }

private:
    void finish(DeviceDigest result) {
        progress->hide();
        buttons->setStandardButtons(QDialogButtonBox::Close);
        const auto current = browser->dirLister()->findByUrl(item.url());
        if (result.error.isEmpty()) {
            const auto original = item.entry();
            const auto listed = current.entry();
            for (auto key : {KIO::UDSEntry::UDS_SIZE, KIO::UDSEntry::UDS_MODIFICATION_TIME, KIO::UDSEntry::UDS_INODE})
                if (original.contains(key) && original.numberValue(key) != listed.numberValue(key, -1))
                    result.error = deviceFileChanged();
            if (current.isNull() || !browser->allows(item.url()) || browser->logical(item.url()) != address)
                result.error = deviceFileChanged();
        }
        if (!result.error.isEmpty()) {
            method->setEnabled(false);
            expected->setEnabled(false);
            notice->setText(result.error);
            return;
        }
        values = std::move(result.values);
        copy->setEnabled(true);
        displayValue();
    }

    static bool hexInput(const QString &input) {
        return std::all_of(input.begin(), input.end(), [](QChar c) {
            return (c >= u'0' && c <= u'9') || (c >= u'a' && c <= u'f') || (c >= u'A' && c <= u'F');
        });
    }

    void displayValue() {
        if (values.isEmpty()) return;
        sum->setPlainText(values.at(method->currentIndex()));
        compare();
    }

    void compare() {
        if (!copy->isEnabled()) return;
        const auto input = expected->text().trimmed().toLower();
        if (input.isEmpty()) notice->clear();
        else if (input.size() != method->currentData().toInt() || !hexInput(input))
            notice->setText(deviceLabel("%1 benötigt %2 Hexadezimalzeichen.", "%1 needs %2 hexadecimal characters.")
                            .arg(method->currentText()).arg(method->currentData().toInt()));
        else notice->setText(input == sum->toPlainText() ? deviceLabel("Prüfsummen stimmen überein.", "Checksums match.")
                                                  : deviceLabel("Prüfsummen unterscheiden sich.", "Checksums differ."));
    }

    DeviceOperator *browser;
    KFileItem item;
    QUrl address;
    DeviceHashes stream;
    QStringList values;
    QComboBox *method;
    qint64 bytesRead = 0;
    QProgressBar *progress;
    QDialogButtonBox *buttons;
    QTextEdit *sum;
    QLineEdit *expected;
    QLabel *notice;
    QPushButton *copy;
};
}

void showDeviceChecksum(DeviceOperator *browser, const KFileItem &item, QWidget *parent) {
    auto *dialog = new ChecksumDialog(browser, item, parent);
    dialog->open();
    dialog->start();
}
