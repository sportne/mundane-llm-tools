// Synthetic example of BX-style generated setup. Layout code omitted.
#include <Xm/Form.h>
#include <Xm/Label.h>
#include <Xm/PushB.h>
#include <Xm/TextF.h>

Widget editor, nameEdit, errorLabel;
extern void on_show(Widget, XtPointer, XtPointer);
extern void on_ok(Widget, XtPointer, XtPointer);
extern void on_cancel(Widget, XtPointer, XtPointer);

Widget create_editor(Widget parent) {
    editor = XmCreateFormDialog(parent, const_cast<char *>("editor"), nullptr, 0);
    auto title = XmStringCreateLocalized(const_cast<char *>("Edit name"));
    XtVaSetValues(editor, XmNdialogTitle, title, XmNautoUnmanage, False, nullptr);
    XmStringFree(title);
    nameEdit = XtVaCreateManagedWidget("nameEdit", xmTextFieldWidgetClass, editor, nullptr);
    errorLabel = XtVaCreateManagedWidget("errorLabel", xmLabelWidgetClass, editor, nullptr);
    Widget ok = XtVaCreateManagedWidget("OK", xmPushButtonWidgetClass, editor, nullptr);
    Widget cancel = XtVaCreateManagedWidget("Cancel", xmPushButtonWidgetClass, editor, nullptr);

    XtVaSetValues(editor, XmNdefaultButton, ok, XmNcancelButton, cancel, nullptr);
    XtAddCallback(editor, XmNmapCallback, on_show, nullptr);
    XtAddCallback(nameEdit, XmNactivateCallback, on_ok, nullptr);
    XtAddCallback(ok, XmNactivateCallback, on_ok, nullptr);
    XtAddCallback(cancel, XmNactivateCallback, on_cancel, nullptr);
    return editor;
}
