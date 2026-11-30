#pragma once
#include <QImage>
#include <QList>
#include <QRect>

QList<QRect> x11Outputs();
bool grabX11Pointer(quintptr window);
QImage captureX11(const QRect &area, const QList<QRect> &outputs);
