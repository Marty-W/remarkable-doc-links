import QtQuick 2.0

SidebarRoot {
    id: tableOfContents

    function isCurrentPage(index) {
        return false;
    }

    SidebarHeader {
        h8400022026735033899: "Back"
        onRejected: {
            tableOfContents.rejected();
        }
    }

    TocListContainer {
        bottomMargin: 0
        ListView {
            id: tocListView
            h7712922269353028: Rectangle {
                id: stockDelegate
            }
        }
    }
}
