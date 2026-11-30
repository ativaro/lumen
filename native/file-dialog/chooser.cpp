#include "chooser.h"
#include "filepicker.h"
#include <KWindowSystem>
#include <QApplication>
#include <QCheckBox>
#include <QComboBox>
#include <QDBusConnectionInterface>
#include <QDBusMetaType>
#include <QDBusServiceWatcher>
#include <QDir>
#include <QFileSystemModel>
#include <QFormLayout>
#include <QGridLayout>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QListView>
#include <QMimeDatabase>
#include <QSettings>
#include <QStyle>
#include <QWindow>

namespace {
const QString broker = QStringLiteral("org.freedesktop.portal.Desktop");
using Rule = QPair<uint, QString>;
using Filter = QPair<QString, QList<Rule>>;
using Pair = QPair<QString, QString>;
struct Choice {
    QString id, label;
    QList<Pair> values;
    QString selected;
};
const QDBusArgument &operator>>(const QDBusArgument &a, Choice &c) {
    a.beginStructure();
    a >> c.id >> c.label >> c.values >> c.selected;
    a.endStructure();
    return a;
}
QDBusArgument &operator<<(QDBusArgument &a, const Choice &c) {
    a.beginStructure();
    a << c.id << c.label << c.values << c.selected;
    a.endStructure();
    return a;
}

QString filename(QByteArray bytes) {
    if (bytes.endsWith('\0'))
        bytes.chop(1);
    return bytes.contains('\0') ? QString() : QFile::decodeName(bytes);
}
bool basename(const QString &s) {
    return !s.isEmpty() && s != "." && s != ".." && !s.contains('/') && !s.contains(QChar::Null);
}
QString filterLabel(const Filter &f) {
    QStringList patterns;
    for (const auto &[kind, value] : f.second) {
        if (kind == 0)
            patterns << value;
        else if (kind == 1) {
            if (value.endsWith("/*")) {
                const auto prefix = value.chopped(1);
                for (const auto &mime : QMimeDatabase().allMimeTypes())
                    if (mime.name().startsWith(prefix))
                        patterns << mime.globPatterns();
            } else
                patterns << QMimeDatabase().mimeTypeForName(value).globPatterns();
        }
    }
    patterns.removeDuplicates();
    return f.first + " (" + (patterns.isEmpty() ? QStringLiteral("*") : patterns.join(' ')) + ")";
}

class FileDialog : public QFileDialog {
  public:
    bool manyFolders = false;
    QStringList confirmed;
    void accept() override {
        confirmed.clear();
        if (manyFolders) {
            for (auto *view : findChildren<QAbstractItemView *>()) {
                if (!view->isVisible() ||
                    (view->objectName() != "listView" && view->objectName() != "treeView"))
                    continue;
                for (const auto &index : view->selectionModel()->selectedRows(0)) {
                    const auto path = index.data(QFileSystemModel::FilePathRole).toString();
                    if (QFileInfo(path).isDir())
                        confirmed << path;
                }
            }
            if (!confirmed.isEmpty()) {
                QDialog::accept();
                return;
            }
        }
        QFileDialog::accept();
    }
};

} // namespace

SelectionRequest::SelectionRequest(QFileDialog *d, QString s) : QObject(d), dialog(d), sender(std::move(s)) {}
void SelectionRequest::Close() {
    if (calledFromDBus() && message().service() == sender)
        dialog->reject();
}

void applyFilesTheme() {
    static const QString platformStyle = qApp->style()->name();
    static const QPalette platformPalette = qApp->palette();
    static QString applied;
    auto theme = QSettings("Lumen", "Assistant").value("appearance", "glass").toString();
    if (theme == applied)
        return;
    if (theme == "system") {
        if (!applied.isEmpty()) {
            qApp->setStyleSheet({});
            qApp->setStyle(platformStyle);
            qApp->setPalette(platformPalette);
        }
        applied = theme;
        return;
    }
    QFile f(":/themes.json");
    if (!f.open(QIODevice::ReadOnly))
        return;
    const auto themes = QJsonDocument::fromJson(f.readAll()).object();
    const QString requested = theme;
    if (theme == "lumen")
        theme = "graphite";
    if (theme == "studio")
        theme = "atelier";
    const auto settings = themes[themes.contains(theme) ? theme : QStringLiteral("glass")].toObject();
    const auto c = settings["colors"].toArray();
    if (c.size() != 9)
        return;
    qApp->setStyle("Fusion");
    QPalette p;
    const QList<QPair<QPalette::ColorRole, int>> roles = {
        {QPalette::Window, 0},          {QPalette::Base, 1},
        {QPalette::AlternateBase, 2},   {QPalette::Text, 3},
        {QPalette::WindowText, 3},      {QPalette::ButtonText, 3},
        {QPalette::Button, 4},          {QPalette::Mid, 5},
        {QPalette::Midlight, 2},        {QPalette::Dark, 6},
        {QPalette::PlaceholderText, 6}, {QPalette::Link, 7},
        {QPalette::Highlight, 7},       {QPalette::HighlightedText, 8},
        {QPalette::ToolTipBase, 1},     {QPalette::ToolTipText, 3}};
    for (const auto &[role, n] : roles)
        p.setColor(role, QColor(c[n].toString()));
    for (auto role : {QPalette::Text, QPalette::WindowText, QPalette::ButtonText})
        p.setColor(QPalette::Disabled, role, QColor(c[6].toString()));
    qApp->setPalette(p);
    qApp->setStyleSheet(settings["style"].toString());
    applied = requested;
}

Chooser::Chooser() {
    qDBusRegisterMetaType<Rule>();
    qDBusRegisterMetaType<QList<Rule>>();
    qDBusRegisterMetaType<Filter>();
    qDBusRegisterMetaType<QList<Filter>>();
    qDBusRegisterMetaType<Pair>();
    qDBusRegisterMetaType<QList<Pair>>();
    qDBusRegisterMetaType<Choice>();
    qDBusRegisterMetaType<QList<Choice>>();
    auto *watch = new QDBusServiceWatcher(broker, QDBusConnection::sessionBus(),
                                          QDBusServiceWatcher::WatchForOwnerChange, this);
    connect(watch, &QDBusServiceWatcher::serviceOwnerChanged, this,
            [this](auto, const QString &oldOwner, auto) {
                if (!oldOwner.isEmpty())
                    for (auto *d : std::as_const(dialogs).values())
                        d->reject();
            });
}
uint Chooser::OpenFile(QDBusObjectPath h, QString, QString p, QString t, QVariantMap o, QVariantMap &) {
    return show(Mode::Open, h, p, t, o);
}
uint Chooser::SaveFile(QDBusObjectPath h, QString, QString p, QString t, QVariantMap o, QVariantMap &) {
    return show(Mode::Save, h, p, t, o);
}
uint Chooser::SaveFiles(QDBusObjectPath h, QString, QString p, QString t, QVariantMap o, QVariantMap &) {
    return show(Mode::SaveMany, h, p, t, o);
}

uint Chooser::show(Mode mode, const QDBusObjectPath &handle, const QString &parent, const QString &title,
                   const QVariantMap &o) {
    auto bus = connection();
    const auto call = message();
    const auto key = handle.path();
    if (bus.interface()->serviceOwner(broker).value() != call.service() ||
        !key.startsWith("/org/freedesktop/portal/desktop/request/") || dialogs.contains(key) ||
        dialogs.size() >= 32)
        return 2;

    QStringList filenames;
    if (mode == Mode::SaveMany) {
        for (const auto &b : qdbus_cast<QList<QByteArray>>(o.value("files"))) {
            const auto s = filename(b);
            if (!basename(s) || filenames.size() >= 1024)
                return 2;
            filenames << s;
        }
        if (filenames.isEmpty())
            return 2;
    }
    applyFilesTheme();
    auto *d = new FileDialog;
    d->setOption(QFileDialog::DontUseNativeDialog); // A portal backend must never call itself.
    d->setAttribute(Qt::WA_DeleteOnClose);
    const bool folder = mode == Mode::SaveMany || (mode == Mode::Open && o.value("directory").toBool());
    const bool multiple = mode == Mode::Open && o.value("multiple").toBool();
    d->setAcceptMode(mode == Mode::Save ? QFileDialog::AcceptSave : QFileDialog::AcceptOpen);
    d->setFileMode(folder               ? QFileDialog::Directory
                   : mode == Mode::Save ? QFileDialog::AnyFile
                   : multiple           ? QFileDialog::ExistingFiles
                                        : QFileDialog::ExistingFile);
    d->setOption(QFileDialog::ShowDirsOnly, folder);
    if (!title.isEmpty())
        d->setWindowTitle(title);
    lumen_prepare_file_dialog(d);
    d->manyFolders = multiple && folder;
    if (d->manyFolders)
        for (auto *view : d->findChildren<QAbstractItemView *>())
            if (view->objectName() == "listView" || view->objectName() == "treeView")
                view->setSelectionMode(QAbstractItemView::ExtendedSelection);
    if (o.contains("accept_label"))
        d->setLabelText(QFileDialog::Accept, o.value("accept_label").toString().replace('_', '&'));
    auto dir = filename(o.value("current_folder").toByteArray());
    auto name = o.value("current_name").toString();
    const auto current = filename(o.value("current_file").toByteArray());
    if (mode == Mode::Save && QFileInfo(current).isAbsolute()) {
        dir = QFileInfo(current).absolutePath();
        if (name.isEmpty())
            name = QFileInfo(current).fileName();
    }
    if (QDir::isAbsolutePath(dir) && QFileInfo(dir).isDir())
        d->setDirectory(dir);
    if (mode == Mode::Save && basename(name))
        d->selectFile(name);
    const auto filters = qdbus_cast<QList<Filter>>(o.value("filters"));
    const auto currentFilter = qdbus_cast<Filter>(o.value("current_filter"));
    QStringList labels;
    for (const auto &f : filters)
        labels << filterLabel(f);
    if (!labels.isEmpty()) {
        d->setNameFilters(labels);
        if (filters.contains(currentFilter))
            d->selectNameFilter(labels[filters.indexOf(currentFilter)]);
    }

    auto *form = new QFormLayout;
    auto *grid = qobject_cast<QGridLayout *>(d->layout());
    grid->addLayout(form, grid->rowCount(), 0, 1, grid->columnCount());
    if (!filenames.isEmpty()) {
        auto *summary = new QComboBox(d);
        summary->addItems(filenames);
        summary->setAccessibleName(tr("Files"));
        form->addRow(tr("Files"), summary);
    }
    QList<QPair<QString, QWidget *>> fields;
    for (const auto &c : qdbus_cast<QList<Choice>>(o.value("choices"))) {
        QWidget *field;
        if (c.values.isEmpty()) {
            auto *box = new QCheckBox(d);
            box->setChecked(c.selected == "true");
            field = box;
        } else {
            auto *box = new QComboBox(d);
            for (const auto &[id, label] : c.values)
                box->addItem(label, id);
            const int index = box->findData(c.selected);
            if (index >= 0)
                box->setCurrentIndex(index);
            field = box;
        }
        auto *label = new QLabel(c.label, d);
        label->setTextFormat(Qt::PlainText);
        label->setBuddy(field);
        field->setAccessibleName(c.label);
        form->addRow(label, field);
        fields.append({c.id, field});
    }
    auto *req = new SelectionRequest(d, call.service());
    if (!bus.registerObject(key, req, QDBusConnection::ExportAllSlots)) {
        delete d;
        return 2;
    }
    dialogs.insert(key, d);
    setDelayedReply(true);
    connect(d, &QDialog::finished, this, [=, this](int result) mutable {
        dialogs.remove(key);
        bus.unregisterObject(key);
        QVariantMap response;
        uint status = 1;
        if (result == QDialog::Accepted) {
            QStringList paths = d->confirmed.isEmpty() ? d->selectedFiles() : d->confirmed;
            QStringList uris;
            if (mode == Mode::SaveMany && (paths.size() != 1 || !QFileInfo(paths.first()).isDir()))
                paths.clear();
            if (mode == Mode::SaveMany && !paths.isEmpty()) {
                const QDir dest(paths.first());
                paths.clear();
                QSet<QString> used;
                for (const auto &original : filenames) {
                    QString next = original;
                    int n = 1;
                    const QFileInfo info(original);
                    while (used.contains(next) || QFileInfo::exists(dest.filePath(next)) ||
                           QFileInfo(dest.filePath(next)).isSymLink()) {
                        next = info.completeBaseName() + QStringLiteral(" (%1)").arg(n++);
                        if (!info.suffix().isEmpty())
                            next += '.' + info.suffix();
                    }
                    used.insert(next);
                    paths << dest.filePath(next);
                }
            }
            for (const auto &p : paths) {
                const QFileInfo info(p);
                if (!info.isAbsolute() || (mode == Mode::Open && (folder ? !info.isDir() : !info.isFile()))) {
                    uris.clear();
                    break;
                }
                uris << QUrl::fromLocalFile(p).toString(QUrl::FullyEncoded);
            }
            status = uris.isEmpty() ? 2 : 0;
            if (status == 0) {
                response.insert("uris", uris);
                const int ix = labels.indexOf(d->selectedNameFilter());
                if (ix >= 0)
                    response.insert("current_filter", QVariant::fromValue(filters[ix]));
                QList<Pair> choices;
                for (const auto &[id, field] : fields) {
                    if (auto *combo = qobject_cast<QComboBox *>(field))
                        choices.append({id, combo->currentData().toString()});
                    else
                        choices.append(
                            {id, qobject_cast<QCheckBox *>(field)->isChecked() ? "true" : "false"});
                }
                if (!choices.isEmpty())
                    response.insert("choices", QVariant::fromValue(choices));
            }
        }
        bus.send(call.createReply({status, response}));
    });
    d->setWindowModality(o.value("modal", true).toBool() ? Qt::WindowModal : Qt::NonModal);
    d->winId();
    if (parent.startsWith("x11:")) {
        bool ok = false;
        const auto xid = parent.mid(4).toULongLong(&ok, 16);
        if (ok && xid && QGuiApplication::platformName() == "xcb")
            KWindowSystem::setMainWindow(d->windowHandle(), WId(xid));
    } else if (parent.startsWith("wayland:") && QGuiApplication::platformName().startsWith("wayland"))
        KWindowSystem::setMainWindow(d->windowHandle(), parent.mid(8));
    d->show();
    return 0;
}
