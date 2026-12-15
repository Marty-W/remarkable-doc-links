import QtQuick 2.0

SidebarRoot {
    id: pages

    RM.ActionBar {
        RM.ActionBar.Button {
            iconSource: "qrc:/icons/toc.svg"
        }
    }

    Loader {
        id: tableOfContentsLoader
    }

    PagesGrid {
        id: pagesGrid
        onPageClicked: (page, h7713446884515614) => {
            documentView.openPage(page, h7713446884515614);
        }
    }
}
