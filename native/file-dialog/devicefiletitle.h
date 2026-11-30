#pragma once
#include <QEvent>
#include <QLabel>
#include <QTextDocument>

// Keep the extension visible, including when the user resizes the dialog.
class DeviceFileTitle final : public QLabel {
public:
    DeviceFileTitle(const QString &name, QWidget *parent) : QLabel(parent) {
        setTextFormat(Qt::PlainText);
        setAccessibleName(name);
        setTextInteractionFlags(Qt::TextSelectableByMouse | Qt::TextSelectableByKeyboard);
        setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
        auto heading = font();
        heading.setPointSizeF(heading.pointSizeF() * 1.5);
        heading.setWeight(QFont::Medium);
        setFont(heading);
        fitName();
    }

protected:
    void resizeEvent(QResizeEvent *event) override {
        QLabel::resizeEvent(event);
        fitName();
    }
    void changeEvent(QEvent *event) override {
        QLabel::changeEvent(event);
        if (event->type() == QEvent::FontChange) fitName();
    }

private:
    void fitName() {
        const auto name = accessibleName();
        const auto shown = fontMetrics().elidedText(name, Qt::ElideMiddle, contentsRect().width());
        setText(shown);
        setToolTip(shown == name ? QString() : Qt::convertFromPlainText(name));
    }
};
