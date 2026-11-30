// Shared widget setup for Lumen Files portal requests and in-process desktop dialogs.
#include "filepicker.h"
#include <QFileDialog>
#include <QHeaderView>
#include <QScreen>
#include <QSettings>
#include <QSplitter>
#include <QStandardPaths>
#include <QTreeView>

namespace {
void addPlaces(QFileDialog &d) {
    QList<QUrl> places;
    auto add = [&](const QString &p) {
        const auto url = QUrl::fromLocalFile(p);
        if (QDir::isAbsolutePath(p) && QFileInfo(p).isDir() && !places.contains(url))
            places << url;
    };
    add(QDir::homePath());
    for (auto place : {QStandardPaths::DownloadLocation, QStandardPaths::DesktopLocation,
                       QStandardPaths::DocumentsLocation, QStandardPaths::PicturesLocation,
                       QStandardPaths::MusicLocation, QStandardPaths::MoviesLocation})
        add(QStandardPaths::writableLocation(place));
    for (const auto &p : QSettings("Lumen", "Files").value("favorites").toStringList())
        add(p);
    add("/");
    d.setSidebarUrls(places);
}
}

extern "C" void lumen_prepare_file_dialog(QFileDialog *d) {
    d->setObjectName(QStringLiteral("lumenFilesPicker"));
    d->setSupportedSchemes({"file"});
    d->setViewMode(QFileDialog::Detail);
    if (auto *tree = d->findChild<QTreeView *>("treeView")) {
        auto *header = tree->header();
        header->setStretchLastSection(false);
        header->setSectionResizeMode(0, QHeaderView::Stretch);
        for (int col = 1; col < header->count(); ++col)
            header->setSectionResizeMode(col, QHeaderView::Interactive);
        header->resizeSection(2, d->fontMetrics().horizontalAdvance(QStringLiteral("MMMMMMMMMMMM")));
    }
    addPlaces(*d);
    const auto *screen = d->parentWidget() ? d->parentWidget()->screen() : d->screen();
    const auto area = screen->availableSize();
    d->resize(qMin(900, area.width() * 9 / 10), qMin(570, area.height() * 9 / 10));
    if (auto *split = d->findChild<QSplitter *>()) {
        const int side =
            qMin(d->width() / 3, d->fontMetrics().horizontalAdvance(QStringLiteral("MMMMMMMMMMMMMM")));
        split->setSizes({side, d->width() - side});
    }
    d->setWindowTitle(d->windowTitle() + QStringLiteral(" · Lumen Files"));
}
