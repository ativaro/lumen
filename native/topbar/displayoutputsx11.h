#pragma once

#include <QVariantList>

// Active connectors reported by RandR; Qt may also expose synthetic screens.
QVariantList activeX11Outputs();
