import QtQuick 2.0

Item {
    id: selectionPopoutRoot
    signal cut
    Item {
        id: tools
        RM.SelectionBar.Button {
            id: cutButton
        }
    }
}
