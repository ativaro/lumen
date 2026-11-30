// KKeySequenceWidget briefly inhibits desktop shortcuts while a user records a
// binding. PySide owns the parent widget. The shortcut service checks conflicts
// at save time and never takes a binding away from another action.
#include <KKeySequenceWidget>

extern "C" QWidget *lumen_shortcut_capture(QWidget *parent)
{
    auto *capture = new KKeySequenceWidget(parent);
    capture->setCheckForConflictsAgainst(KKeySequenceWidget::None);
    capture->setMultiKeyShortcutsAllowed(true);
    capture->setPatterns(KKeySequenceRecorder::Modifier | KKeySequenceRecorder::ModifierAndKey | KKeySequenceRecorder::Key);
    return capture;
}
