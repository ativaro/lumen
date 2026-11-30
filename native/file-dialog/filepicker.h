#pragma once
class QFileDialog;

// Configure an existing Qt widget dialog before showing it. Ownership stays with the caller.
extern "C" void lumen_prepare_file_dialog(QFileDialog *dialog);
