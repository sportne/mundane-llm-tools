#include "editdialog.h"
#include <QApplication>

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    Backend backend;
    EditDialog dialog(backend);
    return dialog.windowTitle() == "Edit name" && backend.calls == 0 ? 0 : 1;
}
