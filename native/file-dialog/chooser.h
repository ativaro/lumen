#pragma once
#include <QDBusContext>
#include <QDBusObjectPath>
#include <QFileDialog>
#include <QHash>

class SelectionRequest : public QObject, protected QDBusContext {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.freedesktop.impl.portal.Request")
  public:
    SelectionRequest(QFileDialog *dialog, QString sender);
  public slots:
    void Close();

  private:
    QFileDialog *dialog;
    QString sender;
};

class Chooser : public QObject, protected QDBusContext {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.freedesktop.impl.portal.FileChooser")
  public:
    Chooser();
  public slots:
    uint OpenFile(QDBusObjectPath handle, QString app, QString parent, QString title, QVariantMap options,
                  QVariantMap &results);
    uint SaveFile(QDBusObjectPath handle, QString app, QString parent, QString title, QVariantMap options,
                  QVariantMap &results);
    uint SaveFiles(QDBusObjectPath handle, QString app, QString parent, QString title, QVariantMap options,
                   QVariantMap &results);

  private:
    enum class Mode { Open, Save, SaveMany };
    uint show(Mode mode, const QDBusObjectPath &handle, const QString &parent, const QString &title,
              const QVariantMap &options);
    QHash<QString, QFileDialog *> dialogs;
};
void applyFilesTheme();
