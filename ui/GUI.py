# -*- coding: utf-8 -*-
# ruff: noqa: F401

################################################################################
## Form generated from reading UI file 'GUI.ui'
##
## Created by: Qt User Interface Compiler version 6.10.2
##
## WARNING! All changes made in this file will be lost when recompiling UI file!
################################################################################

from PySide6.QtCore import (QCoreApplication, QDate, QDateTime, QLocale,
    QMetaObject, QObject, QPoint, QRect,
    QSize, QTime, QUrl, Qt)
from PySide6.QtGui import (QBrush, QColor, QConicalGradient, QCursor,
    QFont, QFontDatabase, QGradient, QIcon,
    QImage, QKeySequence, QLinearGradient, QPainter,
    QPalette, QPixmap, QRadialGradient, QTransform)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDockWidget,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QProgressBar, QPushButton,
    QRadioButton, QScrollArea, QSizePolicy, QSlider,
    QSpacerItem, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget)

class Ui_Widget(object):
    accessGroupBox: QGroupBox
    accessLayout: QGridLayout
    addTaskButton: QPushButton
    advancedConfigPage: QWidget
    advancedGroupsLayout: QGridLayout
    allowTestModeCheckBox: QCheckBox
    androidCountLabel: QLabel
    androidDeviceConutLabel: QLabel
    androidNumQSlider: QSlider
    apiPage: QWidget
    apiPageEmptyLabel: QLabel
    apiPageHintLabel: QLabel
    apiPageLayout: QVBoxLayout
    apiPageSpacer: QSpacerItem
    apiPageTitleLabel: QLabel
    apiStatusBadge: QLabel
    autoReplyGroupBox: QGroupBox
    autoReplyLayout: QGridLayout
    autoWindowCheckBox: QCheckBox
    bodyLayout: QHBoxLayout
    brandLabel: QLabel
    browserAdvancedLayout: QGridLayout
    browserAutoInitComboBox: QComboBox
    browserAutoInitLabel: QLabel
    browserButtonsLayout: QHBoxLayout
    browserCleanupButton: QPushButton
    browserCopyDiagnosticsButton: QPushButton
    browserDiagnosticsLayout: QHBoxLayout
    browserDiagnosticsSpacer: QSpacerItem
    browserDownloadProxyComboBox: QComboBox
    browserDownloadProxyLabel: QLabel
    browserGroupBox: QGroupBox
    browserGroupLayout: QVBoxLayout
    browserHintLabel: QLabel
    browserInstallButton: QPushButton
    browserManifestCaptionLabel: QLabel
    browserManifestPathLabel: QLabel
    browserMirrorLabel: QLabel
    browserMirrorLineEdit: QLineEdit
    browserOpenDirButton: QPushButton
    browserOpenManifestButton: QPushButton
    browserPathButton: QPushButton
    browserPinnedVersionLabel: QLabel
    browserPinnedVersionLineEdit: QLineEdit
    browserProbeButton: QPushButton
    browserRedetectButton: QPushButton
    browserSetCurrentButton: QPushButton
    browserShowPathCheckBox: QCheckBox
    browserStatusLabel: QLabel
    browserTable: QTableWidget
    browserTableTitleLabel: QLabel
    browserWizardBackButton: QPushButton
    browserWizardCardsLayout: QHBoxLayout
    browserWizardChooseActions: QHBoxLayout
    browserWizardChooseHintLabel: QLabel
    browserWizardChooseLayout: QVBoxLayout
    browserWizardChoosePage: QWidget
    browserWizardChooseSpacer: QSpacerItem
    browserWizardChromiumCardLabel: QLabel
    browserWizardDetectActions: QHBoxLayout
    browserWizardDetectHintLabel: QLabel
    browserWizardDetectLayout: QVBoxLayout
    browserWizardDetectPage: QWidget
    browserWizardDetectSpacer: QSpacerItem
    browserWizardDoneButton: QPushButton
    browserWizardFirefoxCardLabel: QLabel
    browserWizardFoldButton: QPushButton
    browserWizardHintLabel: QLabel
    browserWizardInstallActions: QHBoxLayout
    browserWizardInstallButton: QPushButton
    browserWizardInstallLayout: QVBoxLayout
    browserWizardInstallPage: QWidget
    browserWizardInstallSpacer: QSpacerItem
    browserWizardManagedRadio: QRadioButton
    browserWizardNextButton: QPushButton
    browserWizardProgressBar: QProgressBar
    browserWizardProgressLabel: QLabel
    browserWizardRescanButton: QPushButton
    browserWizardSkipButton: QPushButton
    browserWizardSkipRadio: QRadioButton
    browserWizardStack: QStackedWidget
    browserWizardSystemRadio: QRadioButton
    browserWizardTable: QTableWidget
    browserWizardTitleLabel: QLabel
    cTimeLabel: QLabel
    captchaCheckBox: QCheckBox
    captchaRateLabel: QLabel
    captchaRateQSlider: QSlider
    captchaRateTitleLabel: QLabel
    captchaReplyInputAbsorbCheckBox: QCheckBox
    chromeCheckBox: QCheckBox
    configStackedWidget: QStackedWidget
    countLabel: QLabel
    curlButton: QPushButton
    detailCloseButton: QPushButton
    detailDockBody: QWidget
    detailDockLayout: QVBoxLayout
    detailDwellCaptionLabel: QLabel
    detailDwellLabel: QLabel
    detailEventEmptyLabel: QLabel
    detailEventList: QListWidget
    detailEventsLayout: QVBoxLayout
    detailEventsPage: QWidget
    detailExitIpCaptionLabel: QLabel
    detailExitIpLabel: QLabel
    detailInfoLayout: QGridLayout
    detailInfoPage: QWidget
    detailInfoSpacer: QSpacerItem
    detailProgressCaptionLabel: QLabel
    detailProgressLabel: QLabel
    detailResultEmptyLabel: QLabel
    detailResultLayout: QVBoxLayout
    detailResultPage: QWidget
    detailResultView: QPlainTextEdit
    detailStartCaptionLabel: QLabel
    detailStartTimeLabel: QLabel
    detailStatusBadge: QLabel
    detailStatusCaptionLabel: QLabel
    detailTabBarLayout: QHBoxLayout
    detailTabBarSpacer: QSpacerItem
    detailTabEventsButton: QPushButton
    detailTabInfoButton: QPushButton
    detailTabResultButton: QPushButton
    detailTabStack: QStackedWidget
    detailTargetCaptionLabel: QLabel
    detailTargetLabel: QLabel
    detailTaskCaptionLabel: QLabel
    detailTaskIdLabel: QLabel
    detailUserAgentCaptionLabel: QLabel
    detailUserAgentLabel: QLabel
    devicePoolBadge: QLabel
    devicesPage: QWidget
    devicesPageEmptyLabel: QLabel
    devicesPageHintLabel: QLabel
    devicesPageLayout: QVBoxLayout
    devicesPageSpacer: QSpacerItem
    devicesPageTitleLabel: QLabel
    enNetTypeCheckBox: QCheckBox
    envGroupBox: QGroupBox
    envLayout: QGridLayout
    gameModeCheckBox: QCheckBox
    highRemainLineEdit: QLineEdit
    highTaskRemainLabel: QLabel
    highTaskTimeLineEdit: QLineEdit
    intervalGroupBox: QGroupBox
    intervalLayout: QGridLayout
    limitsGroupBox: QGroupBox
    limitsHintLabel: QLabel
    limitsLayout: QGridLayout
    logsPage: QWidget
    logsPageEmptyLabel: QLabel
    logsPageHintLabel: QLabel
    logsPageLayout: QVBoxLayout
    logsPageSpacer: QSpacerItem
    logsPageTitleLabel: QLabel
    lowRemainLabel: QLabel
    lowRemainLineEdit: QLineEdit
    lowTaskRemainLabel: QLabel
    lowTaskTimeLineEdit: QLineEdit
    modeSwitchLabel: QLabel
    navFooterLabel: QLabel
    navRailLayout: QVBoxLayout
    navRailSpacer: QSpacerItem
    netTypeCheckBox: QCheckBox
    networkGroupBox: QGroupBox
    networkLayout: QGridLayout
    noEditWechatVerCheckBox: QCheckBox
    noProxyCheckBox: QCheckBox
    numLable: QLabel
    openApiPageButton: QPushButton
    openWrtCheckBox: QCheckBox
    openWrtGroupBox: QGroupBox
    openWrtIDLabel: QLabel
    openWrtIDLineEdit: QLineEdit
    openWrtIPLabel: QLabel
    openWrtIPLineEdit: QLineEdit
    openWrtLayout: QGridLayout
    openWrtTextLabel: QLabel
    openWrtTextLineEdit: QLineEdit
    overLabel: QLabel
    overLabel2: QLabel
    proxiesPage: QWidget
    proxiesPageEmptyLabel: QLabel
    proxiesPageHintLabel: QLabel
    proxiesPageLayout: QVBoxLayout
    proxiesPageSpacer: QSpacerItem
    proxiesPageTitleLabel: QLabel
    proxySelectCheckBox: QCheckBox
    proxyUrl2Label: QLabel
    proxyUrl2LineEdit: QLineEdit
    proxyUrlLabel: QLabel
    proxyUrlLineEdit: QLineEdit
    queueBadge: QLabel
    randomCheckBox: QCheckBox
    ratioGroupBox: QGroupBox
    ratioLayout: QGridLayout
    recordAutomationCheckBox: QCheckBox
    rootLayout: QVBoxLayout
    runActionLayout: QHBoxLayout
    runActionSpacer: QSpacerItem
    runModeHintLabel: QLabel
    runPage: QWidget
    runPageLayout: QVBoxLayout
    runScrollArea: QScrollArea
    runScrollBottomSpacer: QSpacerItem
    runScrollContent: QWidget
    runScrollLayout: QVBoxLayout
    runTaskHeaderLayout: QHBoxLayout
    runTaskHeaderSpacer: QSpacerItem
    runValidationLabel: QLabel
    runtimeGroupBox: QGroupBox
    runtimeLayout: QGridLayout
    scanCountLable: QLabel
    scanHighLineEdit: QLineEdit
    scanLowLineEdit: QLineEdit
    scanModeComboBox: QComboBox
    scanModeLabel: QLabel
    scanOneCountLabel: QLabel
    scanOneLabel: QLabel
    scanOneQSlider: QSlider
    secondLabel: QLabel
    secondLabel2: QLabel
    secondLabel3: QLabel
    settingsPage: QWidget
    settingsPageHintLabel: QLabel
    settingsPageLayout: QVBoxLayout
    settingsPageSpacer: QSpacerItem
    settingsPageTitleLabel: QLabel
    shellLayout: QVBoxLayout
    simpleAccessGroupBox: QGroupBox
    simpleAccessLayout: QGridLayout
    simpleAddTaskButton: QPushButton
    simpleConfigPage: QWidget
    simpleDeviceRatioLabel: QLabel
    simpleDeviceRatioSlider: QSlider
    simpleDeviceRatioValueLabel: QLabel
    simpleDwellLongMaxLineEdit: QLineEdit
    simpleDwellRatioLabel: QLabel
    simpleDwellRatioSlider: QSlider
    simpleDwellRatioTitleLabel: QLabel
    simpleDwellRatioValueLabel: QLabel
    simpleGameModeCheckBox: QCheckBox
    simpleHeadLabel: QLabel
    simpleHeadLayout: QHBoxLayout
    simpleHeadSpacer: QSpacerItem
    simpleIntervalRangeLabel: QLabel
    simpleMaxIntervalMaxLineEdit: QLineEdit
    simpleMaxIntervalMinLineEdit: QLineEdit
    simpleMinIntervalMaxLineEdit: QLineEdit
    simpleMinIntervalMinLineEdit: QLineEdit
    simpleMoreToggleButton: QPushButton
    simpleNoProxyCheckBox: QCheckBox
    simplePageLayout: QVBoxLayout
    simpleProxyRatioLabel: QLabel
    simpleProxyRatioSlider: QSlider
    simpleProxyRatioValueLabel: QLabel
    simpleProxyUrl2Label: QLabel
    simpleProxyUrl2LineEdit: QLineEdit
    simpleProxyUrlLabel: QLabel
    simpleProxyUrlLineEdit: QLineEdit
    simpleQuickGridFrame: QFrame
    simpleQuickGridLayout: QGridLayout
    simpleRatioGroupBox: QGroupBox
    simpleRatioLayout: QGridLayout
    simpleRunGroupBox: QGroupBox
    simpleRunLayout: QGridLayout
    simpleScanModeComboBox: QComboBox
    simpleScanModeLabel: QLabel
    simpleScanMultiMaxLineEdit: QLineEdit
    simpleScanRatioLabel: QLabel
    simpleScanRatioSlider: QSlider
    simpleScanRatioTitleLabel: QLabel
    simpleScanRatioValueLabel: QLabel
    simpleTagLabel: QLabel
    simpleTagLineEdit: QLineEdit
    simpleTaskCountLabel: QLabel
    simpleTaskCountLineEdit: QLineEdit
    simpleTaskIntervalRangeLayout: QHBoxLayout
    simpleTaskIntervalRatioLabel: QLabel
    simpleTaskIntervalRatioSlider: QSlider
    simpleTaskIntervalRatioValueLabel: QLabel
    simpleUrlLabel: QLabel
    simpleUrlLineEdit: QLineEdit
    simulateClickCheckBox: QCheckBox
    simulateClickRateLabel: QLabel
    simulateClickRateQSlider: QSlider
    simulateClickRateTitleLabel: QLabel
    tableWidget: QTableWidget
    tagLineEdit: QLineEdit
    taskCountLineEdit: QLineEdit
    taskEmptyState: QLabel
    taskSectionTitleLabel: QLabel
    taskSummaryLabel: QLabel
    taskTableWidget: QTableWidget
    tasksPage: QWidget
    tasksPageHintLabel: QLabel
    tasksPageTitleLabel: QLabel
    test2Button: QPushButton
    testButton: QPushButton
    topBarDivider: QFrame
    topBarFrame: QFrame
    topBarLayout: QHBoxLayout
    topBarSpacer: QSpacerItem
    topPreviewButton: QPushButton
    topRunButton: QPushButton
    uiDetailDock: QDockWidget
    uiModeComboBox: QComboBox
    uiNavList: QListWidget
    uiNavRail: QFrame
    uiPageStack: QStackedWidget
    urlLabel: QLabel
    urlLineEdit: QLineEdit
    windowTextLabel: QLabel
    def setupUi(self, Widget):
        if not Widget.objectName():
            Widget.setObjectName(u"Widget")
        Widget.resize(1280, 820)
        Widget.setMinimumSize(QSize(1080, 680))
        self.shellLayout = QVBoxLayout(Widget)
        self.shellLayout.setSpacing(0)
        self.shellLayout.setObjectName(u"shellLayout")
        self.shellLayout.setContentsMargins(0, 0, 0, 0)
        self.topBarFrame = QFrame(Widget)
        self.topBarFrame.setObjectName(u"topBarFrame")
        self.topBarFrame.setFrameShape(QFrame.Shape.NoFrame)
        self.topBarFrame.setMinimumSize(QSize(0, 52))
        self.topBarFrame.setMaximumSize(QSize(16777215, 52))
        self.topBarLayout = QHBoxLayout(self.topBarFrame)
        self.topBarLayout.setSpacing(10)
        self.topBarLayout.setObjectName(u"topBarLayout")
        self.topBarLayout.setContentsMargins(14, 8, 14, 8)
        self.brandLabel = QLabel(self.topBarFrame)
        self.brandLabel.setObjectName(u"brandLabel")

        self.topBarLayout.addWidget(self.brandLabel)

        self.topBarDivider = QFrame(self.topBarFrame)
        self.topBarDivider.setObjectName(u"topBarDivider")
        self.topBarDivider.setFrameShape(QFrame.Shape.NoFrame)
        self.topBarDivider.setMinimumSize(QSize(1, 20))
        self.topBarDivider.setMaximumSize(QSize(1, 20))

        self.topBarLayout.addWidget(self.topBarDivider)

        self.apiStatusBadge = QLabel(self.topBarFrame)
        self.apiStatusBadge.setObjectName(u"apiStatusBadge")

        self.topBarLayout.addWidget(self.apiStatusBadge)

        self.devicePoolBadge = QLabel(self.topBarFrame)
        self.devicePoolBadge.setObjectName(u"devicePoolBadge")

        self.topBarLayout.addWidget(self.devicePoolBadge)

        self.queueBadge = QLabel(self.topBarFrame)
        self.queueBadge.setObjectName(u"queueBadge")

        self.topBarLayout.addWidget(self.queueBadge)

        self.browserHintLabel = QLabel(self.topBarFrame)
        self.browserHintLabel.setObjectName(u"browserHintLabel")

        self.topBarLayout.addWidget(self.browserHintLabel)

        self.topBarSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.topBarLayout.addItem(self.topBarSpacer)

        self.modeSwitchLabel = QLabel(self.topBarFrame)
        self.modeSwitchLabel.setObjectName(u"modeSwitchLabel")

        self.topBarLayout.addWidget(self.modeSwitchLabel)

        self.uiModeComboBox = QComboBox(self.topBarFrame)
        self.uiModeComboBox.setObjectName(u"uiModeComboBox")
        self.uiModeComboBox.setMinimumSize(QSize(132, 32))
        self.uiModeComboBox.setMaximumSize(QSize(132, 32))
        sizePolicy = QSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(0)
        sizePolicy.setHeightForWidth(self.uiModeComboBox.sizePolicy().hasHeightForWidth())
        self.uiModeComboBox.setSizePolicy(sizePolicy)

        self.topBarLayout.addWidget(self.uiModeComboBox)

        self.topPreviewButton = QPushButton(self.topBarFrame)
        self.topPreviewButton.setObjectName(u"topPreviewButton")

        self.topBarLayout.addWidget(self.topPreviewButton)

        self.topRunButton = QPushButton(self.topBarFrame)
        self.topRunButton.setObjectName(u"topRunButton")

        self.topBarLayout.addWidget(self.topRunButton)


        self.shellLayout.addWidget(self.topBarFrame)

        self.bodyLayout = QHBoxLayout()
        self.bodyLayout.setSpacing(0)
        self.bodyLayout.setObjectName(u"bodyLayout")
        self.bodyLayout.setContentsMargins(0, 0, 0, 0)
        self.uiNavRail = QFrame(Widget)
        self.uiNavRail.setObjectName(u"uiNavRail")
        self.uiNavRail.setFrameShape(QFrame.Shape.NoFrame)
        self.uiNavRail.setMinimumSize(QSize(56, 0))
        self.uiNavRail.setMaximumSize(QSize(56, 16777215))
        self.navRailLayout = QVBoxLayout(self.uiNavRail)
        self.navRailLayout.setSpacing(6)
        self.navRailLayout.setObjectName(u"navRailLayout")
        self.navRailLayout.setContentsMargins(4, 10, 4, 10)
        self.uiNavList = QListWidget(self.uiNavRail)
        QListWidgetItem(self.uiNavList)
        QListWidgetItem(self.uiNavList)
        QListWidgetItem(self.uiNavList)
        QListWidgetItem(self.uiNavList)
        QListWidgetItem(self.uiNavList)
        QListWidgetItem(self.uiNavList)
        self.uiNavList.setObjectName(u"uiNavList")
        self.uiNavList.setFrameShape(QFrame.Shape.NoFrame)
        self.uiNavList.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.uiNavList.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.uiNavList.setSpacing(2)
        self.uiNavList.setUniformItemSizes(True)

        self.navRailLayout.addWidget(self.uiNavList)

        self.navRailSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.navRailLayout.addItem(self.navRailSpacer)

        self.navFooterLabel = QLabel(self.uiNavRail)
        self.navFooterLabel.setObjectName(u"navFooterLabel")
        self.navFooterLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.navRailLayout.addWidget(self.navFooterLabel)


        self.bodyLayout.addWidget(self.uiNavRail)

        self.uiPageStack = QStackedWidget(Widget)
        self.uiPageStack.setObjectName(u"uiPageStack")
        self.runPage = QWidget()
        self.runPage.setObjectName(u"runPage")
        self.runPageLayout = QVBoxLayout(self.runPage)
        self.runPageLayout.setSpacing(10)
        self.runPageLayout.setObjectName(u"runPageLayout")
        self.runPageLayout.setContentsMargins(12, 12, 12, 12)
        self.runScrollArea = QScrollArea(self.runPage)
        self.runScrollArea.setObjectName(u"runScrollArea")
        self.runScrollArea.setFrameShape(QFrame.Shape.NoFrame)
        self.runScrollArea.setWidgetResizable(True)
        self.runScrollContent = QWidget()
        self.runScrollContent.setObjectName(u"runScrollContent")
        self.runScrollLayout = QVBoxLayout(self.runScrollContent)
        self.runScrollLayout.setSpacing(0)
        self.runScrollLayout.setObjectName(u"runScrollLayout")
        self.runScrollLayout.setContentsMargins(0, 0, 0, 0)
        self.configStackedWidget = QStackedWidget(self.runScrollContent)
        self.configStackedWidget.setObjectName(u"configStackedWidget")
        self.advancedConfigPage = QWidget()
        self.advancedConfigPage.setObjectName(u"advancedConfigPage")
        self.advancedGroupsLayout = QGridLayout(self.advancedConfigPage)
        self.advancedGroupsLayout.setObjectName(u"advancedGroupsLayout")
        self.advancedGroupsLayout.setHorizontalSpacing(10)
        self.advancedGroupsLayout.setVerticalSpacing(10)
        self.advancedGroupsLayout.setContentsMargins(0, 0, 0, 0)
        self.accessGroupBox = QGroupBox(self.advancedConfigPage)
        self.accessGroupBox.setObjectName(u"accessGroupBox")
        self.accessLayout = QGridLayout(self.accessGroupBox)
        self.accessLayout.setObjectName(u"accessLayout")
        self.accessLayout.setHorizontalSpacing(10)
        self.accessLayout.setVerticalSpacing(8)
        self.urlLabel = QLabel(self.accessGroupBox)
        self.urlLabel.setObjectName(u"urlLabel")

        self.accessLayout.addWidget(self.urlLabel, 0, 0, 1, 1)

        self.urlLineEdit = QLineEdit(self.accessGroupBox)
        self.urlLineEdit.setObjectName(u"urlLineEdit")

        self.accessLayout.addWidget(self.urlLineEdit, 0, 1, 1, 2)

        self.curlButton = QPushButton(self.accessGroupBox)
        self.curlButton.setObjectName(u"curlButton")

        self.accessLayout.addWidget(self.curlButton, 0, 3, 1, 1)

        self.proxyUrlLabel = QLabel(self.accessGroupBox)
        self.proxyUrlLabel.setObjectName(u"proxyUrlLabel")

        self.accessLayout.addWidget(self.proxyUrlLabel, 1, 0, 1, 1)

        self.proxyUrlLineEdit = QLineEdit(self.accessGroupBox)
        self.proxyUrlLineEdit.setObjectName(u"proxyUrlLineEdit")

        self.accessLayout.addWidget(self.proxyUrlLineEdit, 1, 1, 1, 2)

        self.testButton = QPushButton(self.accessGroupBox)
        self.testButton.setObjectName(u"testButton")

        self.accessLayout.addWidget(self.testButton, 1, 3, 1, 1)

        self.proxyUrl2Label = QLabel(self.accessGroupBox)
        self.proxyUrl2Label.setObjectName(u"proxyUrl2Label")

        self.accessLayout.addWidget(self.proxyUrl2Label, 2, 0, 1, 1)

        self.proxyUrl2LineEdit = QLineEdit(self.accessGroupBox)
        self.proxyUrl2LineEdit.setObjectName(u"proxyUrl2LineEdit")

        self.accessLayout.addWidget(self.proxyUrl2LineEdit, 2, 1, 1, 2)

        self.test2Button = QPushButton(self.accessGroupBox)
        self.test2Button.setObjectName(u"test2Button")

        self.accessLayout.addWidget(self.test2Button, 2, 3, 1, 1)

        self.noProxyCheckBox = QCheckBox(self.accessGroupBox)
        self.noProxyCheckBox.setObjectName(u"noProxyCheckBox")

        self.accessLayout.addWidget(self.noProxyCheckBox, 3, 0, 1, 4)


        self.advancedGroupsLayout.addWidget(self.accessGroupBox, 0, 0, 1, 1)

        self.runtimeGroupBox = QGroupBox(self.advancedConfigPage)
        self.runtimeGroupBox.setObjectName(u"runtimeGroupBox")
        self.runtimeLayout = QGridLayout(self.runtimeGroupBox)
        self.runtimeLayout.setObjectName(u"runtimeLayout")
        self.runtimeLayout.setHorizontalSpacing(10)
        self.runtimeLayout.setVerticalSpacing(8)
        self.scanCountLable = QLabel(self.runtimeGroupBox)
        self.scanCountLable.setObjectName(u"scanCountLable")

        self.runtimeLayout.addWidget(self.scanCountLable, 0, 0, 1, 1)

        self.scanLowLineEdit = QLineEdit(self.runtimeGroupBox)
        self.scanLowLineEdit.setObjectName(u"scanLowLineEdit")

        self.runtimeLayout.addWidget(self.scanLowLineEdit, 0, 1, 1, 1)

        self.overLabel = QLabel(self.runtimeGroupBox)
        self.overLabel.setObjectName(u"overLabel")

        self.runtimeLayout.addWidget(self.overLabel, 0, 2, 1, 1)

        self.scanHighLineEdit = QLineEdit(self.runtimeGroupBox)
        self.scanHighLineEdit.setObjectName(u"scanHighLineEdit")

        self.runtimeLayout.addWidget(self.scanHighLineEdit, 0, 3, 1, 1)

        self.cTimeLabel = QLabel(self.runtimeGroupBox)
        self.cTimeLabel.setObjectName(u"cTimeLabel")

        self.runtimeLayout.addWidget(self.cTimeLabel, 0, 4, 1, 1)

        self.lowRemainLabel = QLabel(self.runtimeGroupBox)
        self.lowRemainLabel.setObjectName(u"lowRemainLabel")

        self.runtimeLayout.addWidget(self.lowRemainLabel, 1, 0, 1, 1)

        self.lowRemainLineEdit = QLineEdit(self.runtimeGroupBox)
        self.lowRemainLineEdit.setObjectName(u"lowRemainLineEdit")

        self.runtimeLayout.addWidget(self.lowRemainLineEdit, 1, 1, 1, 1)

        self.overLabel2 = QLabel(self.runtimeGroupBox)
        self.overLabel2.setObjectName(u"overLabel2")

        self.runtimeLayout.addWidget(self.overLabel2, 1, 2, 1, 1)

        self.highRemainLineEdit = QLineEdit(self.runtimeGroupBox)
        self.highRemainLineEdit.setObjectName(u"highRemainLineEdit")

        self.runtimeLayout.addWidget(self.highRemainLineEdit, 1, 3, 1, 1)

        self.secondLabel = QLabel(self.runtimeGroupBox)
        self.secondLabel.setObjectName(u"secondLabel")

        self.runtimeLayout.addWidget(self.secondLabel, 1, 4, 1, 1)


        self.advancedGroupsLayout.addWidget(self.runtimeGroupBox, 0, 1, 1, 1)

        self.intervalGroupBox = QGroupBox(self.advancedConfigPage)
        self.intervalGroupBox.setObjectName(u"intervalGroupBox")
        self.intervalLayout = QGridLayout(self.intervalGroupBox)
        self.intervalLayout.setObjectName(u"intervalLayout")
        self.intervalLayout.setHorizontalSpacing(10)
        self.intervalLayout.setVerticalSpacing(8)
        self.lowTaskRemainLabel = QLabel(self.intervalGroupBox)
        self.lowTaskRemainLabel.setObjectName(u"lowTaskRemainLabel")

        self.intervalLayout.addWidget(self.lowTaskRemainLabel, 0, 0, 1, 1)

        self.lowTaskTimeLineEdit = QLineEdit(self.intervalGroupBox)
        self.lowTaskTimeLineEdit.setObjectName(u"lowTaskTimeLineEdit")

        self.intervalLayout.addWidget(self.lowTaskTimeLineEdit, 0, 1, 1, 1)

        self.secondLabel3 = QLabel(self.intervalGroupBox)
        self.secondLabel3.setObjectName(u"secondLabel3")

        self.intervalLayout.addWidget(self.secondLabel3, 0, 2, 1, 1)

        self.highTaskRemainLabel = QLabel(self.intervalGroupBox)
        self.highTaskRemainLabel.setObjectName(u"highTaskRemainLabel")

        self.intervalLayout.addWidget(self.highTaskRemainLabel, 0, 3, 1, 1)

        self.highTaskTimeLineEdit = QLineEdit(self.intervalGroupBox)
        self.highTaskTimeLineEdit.setObjectName(u"highTaskTimeLineEdit")

        self.intervalLayout.addWidget(self.highTaskTimeLineEdit, 0, 4, 1, 1)

        self.secondLabel2 = QLabel(self.intervalGroupBox)
        self.secondLabel2.setObjectName(u"secondLabel2")

        self.intervalLayout.addWidget(self.secondLabel2, 0, 5, 1, 1)

        self.countLabel = QLabel(self.intervalGroupBox)
        self.countLabel.setObjectName(u"countLabel")

        self.intervalLayout.addWidget(self.countLabel, 1, 0, 1, 1)

        self.taskCountLineEdit = QLineEdit(self.intervalGroupBox)
        self.taskCountLineEdit.setObjectName(u"taskCountLineEdit")

        self.intervalLayout.addWidget(self.taskCountLineEdit, 1, 1, 1, 1)

        self.numLable = QLabel(self.intervalGroupBox)
        self.numLable.setObjectName(u"numLable")

        self.intervalLayout.addWidget(self.numLable, 1, 2, 1, 1)


        self.advancedGroupsLayout.addWidget(self.intervalGroupBox, 1, 0, 1, 1)

        self.ratioGroupBox = QGroupBox(self.advancedConfigPage)
        self.ratioGroupBox.setObjectName(u"ratioGroupBox")
        self.ratioLayout = QGridLayout(self.ratioGroupBox)
        self.ratioLayout.setObjectName(u"ratioLayout")
        self.ratioLayout.setHorizontalSpacing(10)
        self.ratioLayout.setVerticalSpacing(8)
        self.scanOneLabel = QLabel(self.ratioGroupBox)
        self.scanOneLabel.setObjectName(u"scanOneLabel")

        self.ratioLayout.addWidget(self.scanOneLabel, 0, 0, 1, 1)

        self.scanOneQSlider = QSlider(self.ratioGroupBox)
        self.scanOneQSlider.setObjectName(u"scanOneQSlider")
        self.scanOneQSlider.setMaximum(100)
        self.scanOneQSlider.setOrientation(Qt.Orientation.Horizontal)
        self.scanOneQSlider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.scanOneQSlider.setTickInterval(10)

        self.ratioLayout.addWidget(self.scanOneQSlider, 0, 1, 1, 2)

        self.scanOneCountLabel = QLabel(self.ratioGroupBox)
        self.scanOneCountLabel.setObjectName(u"scanOneCountLabel")

        self.ratioLayout.addWidget(self.scanOneCountLabel, 0, 3, 1, 1)

        self.androidCountLabel = QLabel(self.ratioGroupBox)
        self.androidCountLabel.setObjectName(u"androidCountLabel")

        self.ratioLayout.addWidget(self.androidCountLabel, 1, 0, 1, 1)

        self.androidNumQSlider = QSlider(self.ratioGroupBox)
        self.androidNumQSlider.setObjectName(u"androidNumQSlider")
        self.androidNumQSlider.setMaximum(100)
        self.androidNumQSlider.setOrientation(Qt.Orientation.Horizontal)
        self.androidNumQSlider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.androidNumQSlider.setTickInterval(10)

        self.ratioLayout.addWidget(self.androidNumQSlider, 1, 1, 1, 2)

        self.androidDeviceConutLabel = QLabel(self.ratioGroupBox)
        self.androidDeviceConutLabel.setObjectName(u"androidDeviceConutLabel")

        self.ratioLayout.addWidget(self.androidDeviceConutLabel, 1, 3, 1, 1)

        self.randomCheckBox = QCheckBox(self.ratioGroupBox)
        self.randomCheckBox.setObjectName(u"randomCheckBox")

        self.ratioLayout.addWidget(self.randomCheckBox, 2, 0, 1, 4)


        self.advancedGroupsLayout.addWidget(self.ratioGroupBox, 1, 1, 1, 1)

        self.envGroupBox = QGroupBox(self.advancedConfigPage)
        self.envGroupBox.setObjectName(u"envGroupBox")
        self.envLayout = QGridLayout(self.envGroupBox)
        self.envLayout.setObjectName(u"envLayout")
        self.envLayout.setHorizontalSpacing(10)
        self.envLayout.setVerticalSpacing(8)
        self.scanModeLabel = QLabel(self.envGroupBox)
        self.scanModeLabel.setObjectName(u"scanModeLabel")

        self.envLayout.addWidget(self.scanModeLabel, 0, 0, 1, 1)

        self.scanModeComboBox = QComboBox(self.envGroupBox)
        self.scanModeComboBox.setObjectName(u"scanModeComboBox")

        self.envLayout.addWidget(self.scanModeComboBox, 0, 1, 1, 1)

        self.autoWindowCheckBox = QCheckBox(self.envGroupBox)
        self.autoWindowCheckBox.setObjectName(u"autoWindowCheckBox")

        self.envLayout.addWidget(self.autoWindowCheckBox, 1, 0, 1, 1)

        self.chromeCheckBox = QCheckBox(self.envGroupBox)
        self.chromeCheckBox.setObjectName(u"chromeCheckBox")

        self.envLayout.addWidget(self.chromeCheckBox, 1, 1, 1, 1)

        self.noEditWechatVerCheckBox = QCheckBox(self.envGroupBox)
        self.noEditWechatVerCheckBox.setObjectName(u"noEditWechatVerCheckBox")

        self.envLayout.addWidget(self.noEditWechatVerCheckBox, 2, 0, 1, 2)


        self.advancedGroupsLayout.addWidget(self.envGroupBox, 2, 0, 1, 1)

        self.networkGroupBox = QGroupBox(self.advancedConfigPage)
        self.networkGroupBox.setObjectName(u"networkGroupBox")
        self.networkLayout = QGridLayout(self.networkGroupBox)
        self.networkLayout.setObjectName(u"networkLayout")
        self.networkLayout.setHorizontalSpacing(10)
        self.networkLayout.setVerticalSpacing(8)
        self.netTypeCheckBox = QCheckBox(self.networkGroupBox)
        self.netTypeCheckBox.setObjectName(u"netTypeCheckBox")

        self.networkLayout.addWidget(self.netTypeCheckBox, 0, 0, 1, 1)

        self.enNetTypeCheckBox = QCheckBox(self.networkGroupBox)
        self.enNetTypeCheckBox.setObjectName(u"enNetTypeCheckBox")

        self.networkLayout.addWidget(self.enNetTypeCheckBox, 0, 1, 1, 1)

        self.proxySelectCheckBox = QCheckBox(self.networkGroupBox)
        self.proxySelectCheckBox.setObjectName(u"proxySelectCheckBox")

        self.networkLayout.addWidget(self.proxySelectCheckBox, 1, 0, 1, 1)

        self.gameModeCheckBox = QCheckBox(self.networkGroupBox)
        self.gameModeCheckBox.setObjectName(u"gameModeCheckBox")

        self.networkLayout.addWidget(self.gameModeCheckBox, 1, 1, 1, 1)


        self.advancedGroupsLayout.addWidget(self.networkGroupBox, 2, 1, 1, 1)

        self.autoReplyGroupBox = QGroupBox(self.advancedConfigPage)
        self.autoReplyGroupBox.setObjectName(u"autoReplyGroupBox")
        self.autoReplyLayout = QGridLayout(self.autoReplyGroupBox)
        self.autoReplyLayout.setObjectName(u"autoReplyLayout")
        self.autoReplyLayout.setHorizontalSpacing(10)
        self.autoReplyLayout.setVerticalSpacing(8)
        self.captchaCheckBox = QCheckBox(self.autoReplyGroupBox)
        self.captchaCheckBox.setObjectName(u"captchaCheckBox")

        self.autoReplyLayout.addWidget(self.captchaCheckBox, 0, 0, 1, 1)

        self.captchaRateTitleLabel = QLabel(self.autoReplyGroupBox)
        self.captchaRateTitleLabel.setObjectName(u"captchaRateTitleLabel")

        self.autoReplyLayout.addWidget(self.captchaRateTitleLabel, 0, 1, 1, 1)

        self.captchaRateQSlider = QSlider(self.autoReplyGroupBox)
        self.captchaRateQSlider.setObjectName(u"captchaRateQSlider")
        self.captchaRateQSlider.setMaximum(100)
        self.captchaRateQSlider.setOrientation(Qt.Orientation.Horizontal)
        self.captchaRateQSlider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.captchaRateQSlider.setTickInterval(10)

        self.autoReplyLayout.addWidget(self.captchaRateQSlider, 0, 2, 1, 2)

        self.captchaRateLabel = QLabel(self.autoReplyGroupBox)
        self.captchaRateLabel.setObjectName(u"captchaRateLabel")

        self.autoReplyLayout.addWidget(self.captchaRateLabel, 0, 4, 1, 1)

        self.captchaReplyInputAbsorbCheckBox = QCheckBox(self.autoReplyGroupBox)
        self.captchaReplyInputAbsorbCheckBox.setObjectName(u"captchaReplyInputAbsorbCheckBox")

        self.autoReplyLayout.addWidget(self.captchaReplyInputAbsorbCheckBox, 1, 0, 1, 3)

        self.simulateClickCheckBox = QCheckBox(self.autoReplyGroupBox)
        self.simulateClickCheckBox.setObjectName(u"simulateClickCheckBox")

        self.autoReplyLayout.addWidget(self.simulateClickCheckBox, 2, 0, 1, 1)

        self.simulateClickRateTitleLabel = QLabel(self.autoReplyGroupBox)
        self.simulateClickRateTitleLabel.setObjectName(u"simulateClickRateTitleLabel")

        self.autoReplyLayout.addWidget(self.simulateClickRateTitleLabel, 2, 1, 1, 1)

        self.simulateClickRateQSlider = QSlider(self.autoReplyGroupBox)
        self.simulateClickRateQSlider.setObjectName(u"simulateClickRateQSlider")
        self.simulateClickRateQSlider.setMaximum(100)
        self.simulateClickRateQSlider.setOrientation(Qt.Orientation.Horizontal)
        self.simulateClickRateQSlider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.simulateClickRateQSlider.setTickInterval(10)

        self.autoReplyLayout.addWidget(self.simulateClickRateQSlider, 2, 2, 1, 2)

        self.simulateClickRateLabel = QLabel(self.autoReplyGroupBox)
        self.simulateClickRateLabel.setObjectName(u"simulateClickRateLabel")

        self.autoReplyLayout.addWidget(self.simulateClickRateLabel, 2, 4, 1, 1)


        self.advancedGroupsLayout.addWidget(self.autoReplyGroupBox, 3, 0, 1, 1)

        self.limitsGroupBox = QGroupBox(self.advancedConfigPage)
        self.limitsGroupBox.setObjectName(u"limitsGroupBox")
        self.limitsLayout = QGridLayout(self.limitsGroupBox)
        self.limitsLayout.setObjectName(u"limitsLayout")
        self.limitsLayout.setHorizontalSpacing(10)
        self.limitsLayout.setVerticalSpacing(8)
        self.windowTextLabel = QLabel(self.limitsGroupBox)
        self.windowTextLabel.setObjectName(u"windowTextLabel")

        self.limitsLayout.addWidget(self.windowTextLabel, 0, 0, 1, 1)

        self.tagLineEdit = QLineEdit(self.limitsGroupBox)
        self.tagLineEdit.setObjectName(u"tagLineEdit")

        self.limitsLayout.addWidget(self.tagLineEdit, 0, 1, 1, 2)

        self.allowTestModeCheckBox = QCheckBox(self.limitsGroupBox)
        self.allowTestModeCheckBox.setObjectName(u"allowTestModeCheckBox")

        self.limitsLayout.addWidget(self.allowTestModeCheckBox, 1, 0, 1, 3)

        self.recordAutomationCheckBox = QCheckBox(self.limitsGroupBox)
        self.recordAutomationCheckBox.setObjectName(u"recordAutomationCheckBox")

        self.limitsLayout.addWidget(self.recordAutomationCheckBox, 2, 0, 1, 3)

        self.limitsHintLabel = QLabel(self.limitsGroupBox)
        self.limitsHintLabel.setObjectName(u"limitsHintLabel")

        self.limitsLayout.addWidget(self.limitsHintLabel, 3, 0, 1, 3)


        self.advancedGroupsLayout.addWidget(self.limitsGroupBox, 3, 1, 1, 1)

        self.openWrtGroupBox = QGroupBox(self.advancedConfigPage)
        self.openWrtGroupBox.setObjectName(u"openWrtGroupBox")
        self.openWrtGroupBox.setVisible(False)
        self.openWrtLayout = QGridLayout(self.openWrtGroupBox)
        self.openWrtLayout.setObjectName(u"openWrtLayout")
        self.openWrtLayout.setHorizontalSpacing(10)
        self.openWrtLayout.setVerticalSpacing(8)
        self.openWrtCheckBox = QCheckBox(self.openWrtGroupBox)
        self.openWrtCheckBox.setObjectName(u"openWrtCheckBox")

        self.openWrtLayout.addWidget(self.openWrtCheckBox, 0, 0, 1, 1)

        self.openWrtIPLabel = QLabel(self.openWrtGroupBox)
        self.openWrtIPLabel.setObjectName(u"openWrtIPLabel")

        self.openWrtLayout.addWidget(self.openWrtIPLabel, 0, 1, 1, 1)

        self.openWrtIPLineEdit = QLineEdit(self.openWrtGroupBox)
        self.openWrtIPLineEdit.setObjectName(u"openWrtIPLineEdit")

        self.openWrtLayout.addWidget(self.openWrtIPLineEdit, 0, 2, 1, 1)

        self.openWrtTextLabel = QLabel(self.openWrtGroupBox)
        self.openWrtTextLabel.setObjectName(u"openWrtTextLabel")

        self.openWrtLayout.addWidget(self.openWrtTextLabel, 0, 3, 1, 1)

        self.openWrtTextLineEdit = QLineEdit(self.openWrtGroupBox)
        self.openWrtTextLineEdit.setObjectName(u"openWrtTextLineEdit")

        self.openWrtLayout.addWidget(self.openWrtTextLineEdit, 0, 4, 1, 1)

        self.openWrtIDLabel = QLabel(self.openWrtGroupBox)
        self.openWrtIDLabel.setObjectName(u"openWrtIDLabel")

        self.openWrtLayout.addWidget(self.openWrtIDLabel, 0, 5, 1, 1)

        self.openWrtIDLineEdit = QLineEdit(self.openWrtGroupBox)
        self.openWrtIDLineEdit.setObjectName(u"openWrtIDLineEdit")

        self.openWrtLayout.addWidget(self.openWrtIDLineEdit, 0, 6, 1, 1)


        self.advancedGroupsLayout.addWidget(self.openWrtGroupBox, 4, 0, 1, 2)

        self.configStackedWidget.addWidget(self.advancedConfigPage)
        self.simpleConfigPage = QWidget()
        self.simpleConfigPage.setObjectName(u"simpleConfigPage")
        self.simplePageLayout = QVBoxLayout(self.simpleConfigPage)
        self.simplePageLayout.setSpacing(8)
        self.simplePageLayout.setObjectName(u"simplePageLayout")
        self.simplePageLayout.setContentsMargins(2, 0, 2, 2)
        self.simpleHeadLayout = QHBoxLayout()
        self.simpleHeadLayout.setSpacing(8)
        self.simpleHeadLayout.setObjectName(u"simpleHeadLayout")
        self.simpleHeadLabel = QLabel(self.simpleConfigPage)
        self.simpleHeadLabel.setObjectName(u"simpleHeadLabel")

        self.simpleHeadLayout.addWidget(self.simpleHeadLabel)

        self.simpleHeadSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.simpleHeadLayout.addItem(self.simpleHeadSpacer)

        self.simpleMoreToggleButton = QPushButton(self.simpleConfigPage)
        self.simpleMoreToggleButton.setObjectName(u"simpleMoreToggleButton")
        self.simpleMoreToggleButton.setCheckable(True)

        self.simpleHeadLayout.addWidget(self.simpleMoreToggleButton)


        self.simplePageLayout.addLayout(self.simpleHeadLayout)

        self.simpleQuickGridFrame = QFrame(self.simpleConfigPage)
        self.simpleQuickGridFrame.setObjectName(u"simpleQuickGridFrame")
        self.simpleQuickGridFrame.setFrameShape(QFrame.Shape.NoFrame)
        self.simpleQuickGridLayout = QGridLayout(self.simpleQuickGridFrame)
        self.simpleQuickGridLayout.setObjectName(u"simpleQuickGridLayout")
        self.simpleQuickGridLayout.setHorizontalSpacing(12)
        self.simpleQuickGridLayout.setVerticalSpacing(12)
        self.simpleQuickGridLayout.setContentsMargins(0, 0, 0, 0)
        self.simpleRunGroupBox = QGroupBox(self.simpleQuickGridFrame)
        self.simpleRunGroupBox.setObjectName(u"simpleRunGroupBox")
        self.simpleRunLayout = QGridLayout(self.simpleRunGroupBox)
        self.simpleRunLayout.setObjectName(u"simpleRunLayout")
        self.simpleRunLayout.setHorizontalSpacing(10)
        self.simpleRunLayout.setVerticalSpacing(9)
        self.simpleRunLayout.setContentsMargins(16, 22, 16, 16)
        self.simpleUrlLabel = QLabel(self.simpleRunGroupBox)
        self.simpleUrlLabel.setObjectName(u"simpleUrlLabel")

        self.simpleRunLayout.addWidget(self.simpleUrlLabel, 0, 0, 1, 1)

        self.simpleUrlLineEdit = QLineEdit(self.simpleRunGroupBox)
        self.simpleUrlLineEdit.setObjectName(u"simpleUrlLineEdit")

        self.simpleRunLayout.addWidget(self.simpleUrlLineEdit, 0, 1, 1, 3)

        self.simpleScanModeLabel = QLabel(self.simpleRunGroupBox)
        self.simpleScanModeLabel.setObjectName(u"simpleScanModeLabel")

        self.simpleRunLayout.addWidget(self.simpleScanModeLabel, 1, 0, 1, 1)

        self.simpleScanModeComboBox = QComboBox(self.simpleRunGroupBox)
        self.simpleScanModeComboBox.setObjectName(u"simpleScanModeComboBox")

        self.simpleRunLayout.addWidget(self.simpleScanModeComboBox, 1, 1, 1, 1)

        self.simpleTaskCountLabel = QLabel(self.simpleRunGroupBox)
        self.simpleTaskCountLabel.setObjectName(u"simpleTaskCountLabel")

        self.simpleRunLayout.addWidget(self.simpleTaskCountLabel, 1, 2, 1, 1)

        self.simpleTaskCountLineEdit = QLineEdit(self.simpleRunGroupBox)
        self.simpleTaskCountLineEdit.setObjectName(u"simpleTaskCountLineEdit")

        self.simpleRunLayout.addWidget(self.simpleTaskCountLineEdit, 1, 3, 1, 1)

        self.simpleScanRatioLabel = QLabel(self.simpleRunGroupBox)
        self.simpleScanRatioLabel.setObjectName(u"simpleScanRatioLabel")

        self.simpleRunLayout.addWidget(self.simpleScanRatioLabel, 2, 0, 1, 1)

        self.simpleScanMultiMaxLineEdit = QLineEdit(self.simpleRunGroupBox)
        self.simpleScanMultiMaxLineEdit.setObjectName(u"simpleScanMultiMaxLineEdit")
        self.simpleScanMultiMaxLineEdit.setMaximumSize(QSize(56, 16777215))

        self.simpleRunLayout.addWidget(self.simpleScanMultiMaxLineEdit, 2, 1, 1, 1)

        self.simpleDwellRatioLabel = QLabel(self.simpleRunGroupBox)
        self.simpleDwellRatioLabel.setObjectName(u"simpleDwellRatioLabel")

        self.simpleRunLayout.addWidget(self.simpleDwellRatioLabel, 2, 2, 1, 1)

        self.simpleDwellLongMaxLineEdit = QLineEdit(self.simpleRunGroupBox)
        self.simpleDwellLongMaxLineEdit.setObjectName(u"simpleDwellLongMaxLineEdit")
        self.simpleDwellLongMaxLineEdit.setMaximumSize(QSize(56, 16777215))

        self.simpleRunLayout.addWidget(self.simpleDwellLongMaxLineEdit, 2, 3, 1, 1)

        self.simpleProxyUrlLabel = QLabel(self.simpleRunGroupBox)
        self.simpleProxyUrlLabel.setObjectName(u"simpleProxyUrlLabel")

        self.simpleRunLayout.addWidget(self.simpleProxyUrlLabel, 3, 0, 1, 1)

        self.simpleProxyUrlLineEdit = QLineEdit(self.simpleRunGroupBox)
        self.simpleProxyUrlLineEdit.setObjectName(u"simpleProxyUrlLineEdit")

        self.simpleRunLayout.addWidget(self.simpleProxyUrlLineEdit, 3, 1, 1, 3)

        self.simpleAddTaskButton = QPushButton(self.simpleRunGroupBox)
        self.simpleAddTaskButton.setObjectName(u"simpleAddTaskButton")

        self.simpleRunLayout.addWidget(self.simpleAddTaskButton, 4, 0, 1, 4)


        self.simpleQuickGridLayout.addWidget(self.simpleRunGroupBox, 0, 0, 1, 1)

        self.simpleAccessGroupBox = QGroupBox(self.simpleQuickGridFrame)
        self.simpleAccessGroupBox.setObjectName(u"simpleAccessGroupBox")
        self.simpleAccessGroupBox.setVisible(False)
        self.simpleAccessLayout = QGridLayout(self.simpleAccessGroupBox)
        self.simpleAccessLayout.setObjectName(u"simpleAccessLayout")
        self.simpleAccessLayout.setHorizontalSpacing(10)
        self.simpleAccessLayout.setVerticalSpacing(9)
        self.simpleAccessLayout.setContentsMargins(16, 22, 16, 16)
        self.simpleProxyUrl2Label = QLabel(self.simpleAccessGroupBox)
        self.simpleProxyUrl2Label.setObjectName(u"simpleProxyUrl2Label")

        self.simpleAccessLayout.addWidget(self.simpleProxyUrl2Label, 0, 0, 1, 1)

        self.simpleProxyUrl2LineEdit = QLineEdit(self.simpleAccessGroupBox)
        self.simpleProxyUrl2LineEdit.setObjectName(u"simpleProxyUrl2LineEdit")

        self.simpleAccessLayout.addWidget(self.simpleProxyUrl2LineEdit, 0, 1, 1, 3)

        self.simpleTagLabel = QLabel(self.simpleAccessGroupBox)
        self.simpleTagLabel.setObjectName(u"simpleTagLabel")

        self.simpleAccessLayout.addWidget(self.simpleTagLabel, 1, 0, 1, 1)

        self.simpleTagLineEdit = QLineEdit(self.simpleAccessGroupBox)
        self.simpleTagLineEdit.setObjectName(u"simpleTagLineEdit")

        self.simpleAccessLayout.addWidget(self.simpleTagLineEdit, 1, 1, 1, 3)

        self.simpleGameModeCheckBox = QCheckBox(self.simpleAccessGroupBox)
        self.simpleGameModeCheckBox.setObjectName(u"simpleGameModeCheckBox")

        self.simpleAccessLayout.addWidget(self.simpleGameModeCheckBox, 2, 0, 1, 1)

        self.simpleNoProxyCheckBox = QCheckBox(self.simpleAccessGroupBox)
        self.simpleNoProxyCheckBox.setObjectName(u"simpleNoProxyCheckBox")

        self.simpleAccessLayout.addWidget(self.simpleNoProxyCheckBox, 2, 1, 1, 3)


        self.simpleQuickGridLayout.addWidget(self.simpleAccessGroupBox, 1, 0, 1, 1)

        self.simpleRatioGroupBox = QGroupBox(self.simpleQuickGridFrame)
        self.simpleRatioGroupBox.setObjectName(u"simpleRatioGroupBox")
        self.simpleRatioGroupBox.setVisible(False)
        self.simpleRatioLayout = QGridLayout(self.simpleRatioGroupBox)
        self.simpleRatioLayout.setObjectName(u"simpleRatioLayout")
        self.simpleRatioLayout.setHorizontalSpacing(8)
        self.simpleRatioLayout.setVerticalSpacing(8)
        self.simpleRatioLayout.setContentsMargins(12, 18, 12, 12)
        self.simpleScanRatioTitleLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleScanRatioTitleLabel.setObjectName(u"simpleScanRatioTitleLabel")

        self.simpleRatioLayout.addWidget(self.simpleScanRatioTitleLabel, 0, 0, 1, 1)

        self.simpleScanRatioSlider = QSlider(self.simpleRatioGroupBox)
        self.simpleScanRatioSlider.setObjectName(u"simpleScanRatioSlider")
        self.simpleScanRatioSlider.setMinimum(0)
        self.simpleScanRatioSlider.setMaximum(100)
        self.simpleScanRatioSlider.setSingleStep(1)
        self.simpleScanRatioSlider.setPageStep(5)
        self.simpleScanRatioSlider.setValue(50)
        self.simpleScanRatioSlider.setOrientation(Qt.Orientation.Horizontal)
        self.simpleScanRatioSlider.setMinimumSize(QSize(260, 0))

        self.simpleRatioLayout.addWidget(self.simpleScanRatioSlider, 0, 1, 1, 2)

        self.simpleScanRatioValueLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleScanRatioValueLabel.setObjectName(u"simpleScanRatioValueLabel")

        self.simpleRatioLayout.addWidget(self.simpleScanRatioValueLabel, 0, 3, 1, 1)

        self.simpleDwellRatioTitleLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleDwellRatioTitleLabel.setObjectName(u"simpleDwellRatioTitleLabel")

        self.simpleRatioLayout.addWidget(self.simpleDwellRatioTitleLabel, 1, 0, 1, 1)

        self.simpleDwellRatioSlider = QSlider(self.simpleRatioGroupBox)
        self.simpleDwellRatioSlider.setObjectName(u"simpleDwellRatioSlider")
        self.simpleDwellRatioSlider.setMinimum(0)
        self.simpleDwellRatioSlider.setMaximum(100)
        self.simpleDwellRatioSlider.setSingleStep(1)
        self.simpleDwellRatioSlider.setPageStep(5)
        self.simpleDwellRatioSlider.setValue(50)
        self.simpleDwellRatioSlider.setOrientation(Qt.Orientation.Horizontal)
        self.simpleDwellRatioSlider.setMinimumSize(QSize(260, 0))

        self.simpleRatioLayout.addWidget(self.simpleDwellRatioSlider, 1, 1, 1, 2)

        self.simpleDwellRatioValueLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleDwellRatioValueLabel.setObjectName(u"simpleDwellRatioValueLabel")

        self.simpleRatioLayout.addWidget(self.simpleDwellRatioValueLabel, 1, 3, 1, 1)

        self.simpleDeviceRatioLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleDeviceRatioLabel.setObjectName(u"simpleDeviceRatioLabel")

        self.simpleRatioLayout.addWidget(self.simpleDeviceRatioLabel, 2, 0, 1, 1)

        self.simpleDeviceRatioSlider = QSlider(self.simpleRatioGroupBox)
        self.simpleDeviceRatioSlider.setObjectName(u"simpleDeviceRatioSlider")
        self.simpleDeviceRatioSlider.setMinimum(0)
        self.simpleDeviceRatioSlider.setMaximum(100)
        self.simpleDeviceRatioSlider.setSingleStep(1)
        self.simpleDeviceRatioSlider.setPageStep(5)
        self.simpleDeviceRatioSlider.setValue(70)
        self.simpleDeviceRatioSlider.setOrientation(Qt.Orientation.Horizontal)
        self.simpleDeviceRatioSlider.setMinimumSize(QSize(260, 0))

        self.simpleRatioLayout.addWidget(self.simpleDeviceRatioSlider, 2, 1, 1, 2)

        self.simpleDeviceRatioValueLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleDeviceRatioValueLabel.setObjectName(u"simpleDeviceRatioValueLabel")

        self.simpleRatioLayout.addWidget(self.simpleDeviceRatioValueLabel, 2, 3, 1, 1)

        self.simpleProxyRatioLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleProxyRatioLabel.setObjectName(u"simpleProxyRatioLabel")

        self.simpleRatioLayout.addWidget(self.simpleProxyRatioLabel, 3, 0, 1, 1)

        self.simpleProxyRatioSlider = QSlider(self.simpleRatioGroupBox)
        self.simpleProxyRatioSlider.setObjectName(u"simpleProxyRatioSlider")
        self.simpleProxyRatioSlider.setMinimum(0)
        self.simpleProxyRatioSlider.setMaximum(100)
        self.simpleProxyRatioSlider.setSingleStep(1)
        self.simpleProxyRatioSlider.setPageStep(5)
        self.simpleProxyRatioSlider.setValue(30)
        self.simpleProxyRatioSlider.setOrientation(Qt.Orientation.Horizontal)
        self.simpleProxyRatioSlider.setMinimumSize(QSize(260, 0))

        self.simpleRatioLayout.addWidget(self.simpleProxyRatioSlider, 3, 1, 1, 2)

        self.simpleProxyRatioValueLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleProxyRatioValueLabel.setObjectName(u"simpleProxyRatioValueLabel")

        self.simpleRatioLayout.addWidget(self.simpleProxyRatioValueLabel, 3, 3, 1, 1)

        self.simpleTaskIntervalRatioLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleTaskIntervalRatioLabel.setObjectName(u"simpleTaskIntervalRatioLabel")

        self.simpleRatioLayout.addWidget(self.simpleTaskIntervalRatioLabel, 4, 0, 1, 1)

        self.simpleTaskIntervalRatioSlider = QSlider(self.simpleRatioGroupBox)
        self.simpleTaskIntervalRatioSlider.setObjectName(u"simpleTaskIntervalRatioSlider")
        self.simpleTaskIntervalRatioSlider.setMinimum(0)
        self.simpleTaskIntervalRatioSlider.setMaximum(100)
        self.simpleTaskIntervalRatioSlider.setSingleStep(1)
        self.simpleTaskIntervalRatioSlider.setPageStep(5)
        self.simpleTaskIntervalRatioSlider.setValue(50)
        self.simpleTaskIntervalRatioSlider.setOrientation(Qt.Orientation.Horizontal)
        self.simpleTaskIntervalRatioSlider.setMinimumSize(QSize(260, 0))

        self.simpleRatioLayout.addWidget(self.simpleTaskIntervalRatioSlider, 4, 1, 1, 2)

        self.simpleTaskIntervalRatioValueLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleTaskIntervalRatioValueLabel.setObjectName(u"simpleTaskIntervalRatioValueLabel")

        self.simpleRatioLayout.addWidget(self.simpleTaskIntervalRatioValueLabel, 4, 3, 1, 1)

        self.simpleIntervalRangeLabel = QLabel(self.simpleRatioGroupBox)
        self.simpleIntervalRangeLabel.setObjectName(u"simpleIntervalRangeLabel")

        self.simpleRatioLayout.addWidget(self.simpleIntervalRangeLabel, 5, 0, 1, 1)

        self.simpleTaskIntervalRangeLayout = QHBoxLayout()
        self.simpleTaskIntervalRangeLayout.setSpacing(4)
        self.simpleTaskIntervalRangeLayout.setObjectName(u"simpleTaskIntervalRangeLayout")
        self.simpleMinIntervalMinLineEdit = QLineEdit(self.simpleRatioGroupBox)
        self.simpleMinIntervalMinLineEdit.setObjectName(u"simpleMinIntervalMinLineEdit")
        self.simpleMinIntervalMinLineEdit.setMaximumSize(QSize(48, 16777215))

        self.simpleTaskIntervalRangeLayout.addWidget(self.simpleMinIntervalMinLineEdit)

        self.simpleMinIntervalMaxLineEdit = QLineEdit(self.simpleRatioGroupBox)
        self.simpleMinIntervalMaxLineEdit.setObjectName(u"simpleMinIntervalMaxLineEdit")
        self.simpleMinIntervalMaxLineEdit.setMaximumSize(QSize(48, 16777215))

        self.simpleTaskIntervalRangeLayout.addWidget(self.simpleMinIntervalMaxLineEdit)

        self.simpleMaxIntervalMinLineEdit = QLineEdit(self.simpleRatioGroupBox)
        self.simpleMaxIntervalMinLineEdit.setObjectName(u"simpleMaxIntervalMinLineEdit")
        self.simpleMaxIntervalMinLineEdit.setMaximumSize(QSize(48, 16777215))

        self.simpleTaskIntervalRangeLayout.addWidget(self.simpleMaxIntervalMinLineEdit)

        self.simpleMaxIntervalMaxLineEdit = QLineEdit(self.simpleRatioGroupBox)
        self.simpleMaxIntervalMaxLineEdit.setObjectName(u"simpleMaxIntervalMaxLineEdit")
        self.simpleMaxIntervalMaxLineEdit.setMaximumSize(QSize(48, 16777215))

        self.simpleTaskIntervalRangeLayout.addWidget(self.simpleMaxIntervalMaxLineEdit)


        self.simpleRatioLayout.addLayout(self.simpleTaskIntervalRangeLayout, 5, 1, 1, 3)


        self.simpleQuickGridLayout.addWidget(self.simpleRatioGroupBox, 0, 1, 2, 1)


        self.simplePageLayout.addWidget(self.simpleQuickGridFrame)

        self.configStackedWidget.addWidget(self.simpleConfigPage)

        self.runScrollLayout.addWidget(self.configStackedWidget)

        self.runScrollBottomSpacer = QSpacerItem(20, 72, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)

        self.runScrollLayout.addItem(self.runScrollBottomSpacer)

        self.runScrollArea.setWidget(self.runScrollContent)

        self.runPageLayout.addWidget(self.runScrollArea)

        self.runActionLayout = QHBoxLayout()
        self.runActionLayout.setSpacing(8)
        self.runActionLayout.setObjectName(u"runActionLayout")
        self.runValidationLabel = QLabel(self.runPage)
        self.runValidationLabel.setObjectName(u"runValidationLabel")
        self.runValidationLabel.setVisible(False)
        self.runValidationLabel.setWordWrap(True)

        self.runActionLayout.addWidget(self.runValidationLabel)

        self.runActionSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.runActionLayout.addItem(self.runActionSpacer)

        self.runModeHintLabel = QLabel(self.runPage)
        self.runModeHintLabel.setObjectName(u"runModeHintLabel")

        self.runActionLayout.addWidget(self.runModeHintLabel)

        self.addTaskButton = QPushButton(self.runPage)
        self.addTaskButton.setObjectName(u"addTaskButton")

        self.runActionLayout.addWidget(self.addTaskButton)


        self.runPageLayout.addLayout(self.runActionLayout)

        self.runTaskHeaderLayout = QHBoxLayout()
        self.runTaskHeaderLayout.setSpacing(8)
        self.runTaskHeaderLayout.setObjectName(u"runTaskHeaderLayout")
        self.taskSectionTitleLabel = QLabel(self.runPage)
        self.taskSectionTitleLabel.setObjectName(u"taskSectionTitleLabel")

        self.runTaskHeaderLayout.addWidget(self.taskSectionTitleLabel)

        self.runTaskHeaderSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.runTaskHeaderLayout.addItem(self.runTaskHeaderSpacer)

        self.taskSummaryLabel = QLabel(self.runPage)
        self.taskSummaryLabel.setObjectName(u"taskSummaryLabel")

        self.runTaskHeaderLayout.addWidget(self.taskSummaryLabel)


        self.runPageLayout.addLayout(self.runTaskHeaderLayout)

        self.taskTableWidget = QTableWidget(self.runPage)
        if (self.taskTableWidget.columnCount() < 6):
            self.taskTableWidget.setColumnCount(6)
        self.taskTableWidget.setObjectName(u"taskTableWidget")
        self.taskTableWidget.setMinimumSize(QSize(0, 170))
        sizePolicy1 = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        sizePolicy1.setHorizontalStretch(0)
        sizePolicy1.setVerticalStretch(0)
        sizePolicy1.setHeightForWidth(self.taskTableWidget.sizePolicy().hasHeightForWidth())
        self.taskTableWidget.setSizePolicy(sizePolicy1)
        self.taskTableWidget.setColumnCount(6)

        self.runPageLayout.addWidget(self.taskTableWidget)

        self.taskEmptyState = QLabel(self.runPage)
        self.taskEmptyState.setObjectName(u"taskEmptyState")
        self.taskEmptyState.setMinimumSize(QSize(0, 150))
        self.taskEmptyState.setMaximumSize(QSize(16777215, 170))
        self.taskEmptyState.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.runPageLayout.addWidget(self.taskEmptyState)

        self.uiPageStack.addWidget(self.runPage)
        self.tasksPage = QWidget()
        self.tasksPage.setObjectName(u"tasksPage")
        self.rootLayout = QVBoxLayout(self.tasksPage)
        self.rootLayout.setSpacing(8)
        self.rootLayout.setObjectName(u"rootLayout")
        self.rootLayout.setContentsMargins(12, 12, 12, 12)
        self.tasksPageTitleLabel = QLabel(self.tasksPage)
        self.tasksPageTitleLabel.setObjectName(u"tasksPageTitleLabel")

        self.rootLayout.addWidget(self.tasksPageTitleLabel)

        self.tasksPageHintLabel = QLabel(self.tasksPage)
        self.tasksPageHintLabel.setObjectName(u"tasksPageHintLabel")
        self.tasksPageHintLabel.setWordWrap(True)

        self.rootLayout.addWidget(self.tasksPageHintLabel)

        self.tableWidget = QTableWidget(self.tasksPage)
        if (self.tableWidget.columnCount() < 14):
            self.tableWidget.setColumnCount(14)
        self.tableWidget.setObjectName(u"tableWidget")
        sizePolicy1.setHeightForWidth(self.tableWidget.sizePolicy().hasHeightForWidth())
        self.tableWidget.setSizePolicy(sizePolicy1)
        self.tableWidget.setColumnCount(14)

        self.rootLayout.addWidget(self.tableWidget)

        self.uiPageStack.addWidget(self.tasksPage)
        self.devicesPage = QWidget()
        self.devicesPage.setObjectName(u"devicesPage")
        self.devicesPageLayout = QVBoxLayout(self.devicesPage)
        self.devicesPageLayout.setSpacing(8)
        self.devicesPageLayout.setObjectName(u"devicesPageLayout")
        self.devicesPageLayout.setContentsMargins(12, 12, 12, 12)
        self.devicesPageTitleLabel = QLabel(self.devicesPage)
        self.devicesPageTitleLabel.setObjectName(u"devicesPageTitleLabel")

        self.devicesPageLayout.addWidget(self.devicesPageTitleLabel)

        self.devicesPageHintLabel = QLabel(self.devicesPage)
        self.devicesPageHintLabel.setObjectName(u"devicesPageHintLabel")
        self.devicesPageHintLabel.setWordWrap(True)

        self.devicesPageLayout.addWidget(self.devicesPageHintLabel)

        self.devicesPageEmptyLabel = QLabel(self.devicesPage)
        self.devicesPageEmptyLabel.setObjectName(u"devicesPageEmptyLabel")
        self.devicesPageEmptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.devicesPageLayout.addWidget(self.devicesPageEmptyLabel)

        self.devicesPageSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.devicesPageLayout.addItem(self.devicesPageSpacer)

        self.uiPageStack.addWidget(self.devicesPage)
        self.proxiesPage = QWidget()
        self.proxiesPage.setObjectName(u"proxiesPage")
        self.proxiesPageLayout = QVBoxLayout(self.proxiesPage)
        self.proxiesPageLayout.setSpacing(8)
        self.proxiesPageLayout.setObjectName(u"proxiesPageLayout")
        self.proxiesPageLayout.setContentsMargins(12, 12, 12, 12)
        self.proxiesPageTitleLabel = QLabel(self.proxiesPage)
        self.proxiesPageTitleLabel.setObjectName(u"proxiesPageTitleLabel")

        self.proxiesPageLayout.addWidget(self.proxiesPageTitleLabel)

        self.proxiesPageHintLabel = QLabel(self.proxiesPage)
        self.proxiesPageHintLabel.setObjectName(u"proxiesPageHintLabel")
        self.proxiesPageHintLabel.setWordWrap(True)

        self.proxiesPageLayout.addWidget(self.proxiesPageHintLabel)

        self.proxiesPageEmptyLabel = QLabel(self.proxiesPage)
        self.proxiesPageEmptyLabel.setObjectName(u"proxiesPageEmptyLabel")
        self.proxiesPageEmptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.proxiesPageLayout.addWidget(self.proxiesPageEmptyLabel)

        self.proxiesPageSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.proxiesPageLayout.addItem(self.proxiesPageSpacer)

        self.uiPageStack.addWidget(self.proxiesPage)
        self.logsPage = QWidget()
        self.logsPage.setObjectName(u"logsPage")
        self.logsPageLayout = QVBoxLayout(self.logsPage)
        self.logsPageLayout.setSpacing(8)
        self.logsPageLayout.setObjectName(u"logsPageLayout")
        self.logsPageLayout.setContentsMargins(12, 12, 12, 12)
        self.logsPageTitleLabel = QLabel(self.logsPage)
        self.logsPageTitleLabel.setObjectName(u"logsPageTitleLabel")

        self.logsPageLayout.addWidget(self.logsPageTitleLabel)

        self.logsPageHintLabel = QLabel(self.logsPage)
        self.logsPageHintLabel.setObjectName(u"logsPageHintLabel")
        self.logsPageHintLabel.setWordWrap(True)

        self.logsPageLayout.addWidget(self.logsPageHintLabel)

        self.logsPageEmptyLabel = QLabel(self.logsPage)
        self.logsPageEmptyLabel.setObjectName(u"logsPageEmptyLabel")
        self.logsPageEmptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.logsPageLayout.addWidget(self.logsPageEmptyLabel)

        self.logsPageSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.logsPageLayout.addItem(self.logsPageSpacer)

        self.uiPageStack.addWidget(self.logsPage)
        self.settingsPage = QWidget()
        self.settingsPage.setObjectName(u"settingsPage")
        self.settingsPageLayout = QVBoxLayout(self.settingsPage)
        self.settingsPageLayout.setSpacing(8)
        self.settingsPageLayout.setObjectName(u"settingsPageLayout")
        self.settingsPageLayout.setContentsMargins(12, 12, 12, 12)
        self.settingsPageTitleLabel = QLabel(self.settingsPage)
        self.settingsPageTitleLabel.setObjectName(u"settingsPageTitleLabel")

        self.settingsPageLayout.addWidget(self.settingsPageTitleLabel)

        self.settingsPageHintLabel = QLabel(self.settingsPage)
        self.settingsPageHintLabel.setObjectName(u"settingsPageHintLabel")
        self.settingsPageHintLabel.setWordWrap(True)

        self.settingsPageLayout.addWidget(self.settingsPageHintLabel)

        self.browserGroupBox = QGroupBox(self.settingsPage)
        self.browserGroupBox.setObjectName(u"browserGroupBox")
        self.browserGroupLayout = QVBoxLayout(self.browserGroupBox)
        self.browserGroupLayout.setSpacing(8)
        self.browserGroupLayout.setObjectName(u"browserGroupLayout")
        self.browserWizardTitleLabel = QLabel(self.browserGroupBox)
        self.browserWizardTitleLabel.setObjectName(u"browserWizardTitleLabel")

        self.browserGroupLayout.addWidget(self.browserWizardTitleLabel)

        self.browserWizardHintLabel = QLabel(self.browserGroupBox)
        self.browserWizardHintLabel.setObjectName(u"browserWizardHintLabel")
        self.browserWizardHintLabel.setWordWrap(True)

        self.browserGroupLayout.addWidget(self.browserWizardHintLabel)

        self.browserWizardStack = QStackedWidget(self.browserGroupBox)
        self.browserWizardStack.setObjectName(u"browserWizardStack")
        self.browserWizardDetectPage = QWidget()
        self.browserWizardDetectPage.setObjectName(u"browserWizardDetectPage")
        self.browserWizardDetectLayout = QVBoxLayout(self.browserWizardDetectPage)
        self.browserWizardDetectLayout.setObjectName(u"browserWizardDetectLayout")
        self.browserWizardDetectLayout.setContentsMargins(0, 0, 0, 0)
        self.browserWizardCardsLayout = QHBoxLayout()
        self.browserWizardCardsLayout.setObjectName(u"browserWizardCardsLayout")
        self.browserWizardChromiumCardLabel = QLabel(self.browserWizardDetectPage)
        self.browserWizardChromiumCardLabel.setObjectName(u"browserWizardChromiumCardLabel")
        self.browserWizardChromiumCardLabel.setWordWrap(True)

        self.browserWizardCardsLayout.addWidget(self.browserWizardChromiumCardLabel)

        self.browserWizardFirefoxCardLabel = QLabel(self.browserWizardDetectPage)
        self.browserWizardFirefoxCardLabel.setObjectName(u"browserWizardFirefoxCardLabel")
        self.browserWizardFirefoxCardLabel.setWordWrap(True)

        self.browserWizardCardsLayout.addWidget(self.browserWizardFirefoxCardLabel)


        self.browserWizardDetectLayout.addLayout(self.browserWizardCardsLayout)

        self.browserWizardTable = QTableWidget(self.browserWizardDetectPage)
        if (self.browserWizardTable.columnCount() < 4):
            self.browserWizardTable.setColumnCount(4)
        self.browserWizardTable.setObjectName(u"browserWizardTable")
        self.browserWizardTable.setMinimumSize(QSize(0, 120))
        self.browserWizardTable.setColumnCount(4)

        self.browserWizardDetectLayout.addWidget(self.browserWizardTable)

        self.browserWizardDetectHintLabel = QLabel(self.browserWizardDetectPage)
        self.browserWizardDetectHintLabel.setObjectName(u"browserWizardDetectHintLabel")
        self.browserWizardDetectHintLabel.setWordWrap(True)

        self.browserWizardDetectLayout.addWidget(self.browserWizardDetectHintLabel)

        self.browserWizardDetectActions = QHBoxLayout()
        self.browserWizardDetectActions.setObjectName(u"browserWizardDetectActions")
        self.browserWizardDetectSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.browserWizardDetectActions.addItem(self.browserWizardDetectSpacer)

        self.browserWizardRescanButton = QPushButton(self.browserWizardDetectPage)
        self.browserWizardRescanButton.setObjectName(u"browserWizardRescanButton")

        self.browserWizardDetectActions.addWidget(self.browserWizardRescanButton)

        self.browserWizardNextButton = QPushButton(self.browserWizardDetectPage)
        self.browserWizardNextButton.setObjectName(u"browserWizardNextButton")

        self.browserWizardDetectActions.addWidget(self.browserWizardNextButton)


        self.browserWizardDetectLayout.addLayout(self.browserWizardDetectActions)

        self.browserWizardStack.addWidget(self.browserWizardDetectPage)
        self.browserWizardChoosePage = QWidget()
        self.browserWizardChoosePage.setObjectName(u"browserWizardChoosePage")
        self.browserWizardChooseLayout = QVBoxLayout(self.browserWizardChoosePage)
        self.browserWizardChooseLayout.setObjectName(u"browserWizardChooseLayout")
        self.browserWizardChooseLayout.setContentsMargins(0, 0, 0, 0)
        self.browserWizardChooseHintLabel = QLabel(self.browserWizardChoosePage)
        self.browserWizardChooseHintLabel.setObjectName(u"browserWizardChooseHintLabel")
        self.browserWizardChooseHintLabel.setWordWrap(True)

        self.browserWizardChooseLayout.addWidget(self.browserWizardChooseHintLabel)

        self.browserWizardManagedRadio = QRadioButton(self.browserWizardChoosePage)
        self.browserWizardManagedRadio.setObjectName(u"browserWizardManagedRadio")
        self.browserWizardManagedRadio.setChecked(True)

        self.browserWizardChooseLayout.addWidget(self.browserWizardManagedRadio)

        self.browserWizardSystemRadio = QRadioButton(self.browserWizardChoosePage)
        self.browserWizardSystemRadio.setObjectName(u"browserWizardSystemRadio")

        self.browserWizardChooseLayout.addWidget(self.browserWizardSystemRadio)

        self.browserWizardSkipRadio = QRadioButton(self.browserWizardChoosePage)
        self.browserWizardSkipRadio.setObjectName(u"browserWizardSkipRadio")

        self.browserWizardChooseLayout.addWidget(self.browserWizardSkipRadio)

        self.browserWizardChooseActions = QHBoxLayout()
        self.browserWizardChooseActions.setObjectName(u"browserWizardChooseActions")
        self.browserWizardBackButton = QPushButton(self.browserWizardChoosePage)
        self.browserWizardBackButton.setObjectName(u"browserWizardBackButton")

        self.browserWizardChooseActions.addWidget(self.browserWizardBackButton)

        self.browserWizardChooseSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.browserWizardChooseActions.addItem(self.browserWizardChooseSpacer)

        self.browserWizardSkipButton = QPushButton(self.browserWizardChoosePage)
        self.browserWizardSkipButton.setObjectName(u"browserWizardSkipButton")

        self.browserWizardChooseActions.addWidget(self.browserWizardSkipButton)

        self.browserWizardInstallButton = QPushButton(self.browserWizardChoosePage)
        self.browserWizardInstallButton.setObjectName(u"browserWizardInstallButton")

        self.browserWizardChooseActions.addWidget(self.browserWizardInstallButton)


        self.browserWizardChooseLayout.addLayout(self.browserWizardChooseActions)

        self.browserWizardStack.addWidget(self.browserWizardChoosePage)
        self.browserWizardInstallPage = QWidget()
        self.browserWizardInstallPage.setObjectName(u"browserWizardInstallPage")
        self.browserWizardInstallLayout = QVBoxLayout(self.browserWizardInstallPage)
        self.browserWizardInstallLayout.setObjectName(u"browserWizardInstallLayout")
        self.browserWizardInstallLayout.setContentsMargins(0, 0, 0, 0)
        self.browserWizardProgressBar = QProgressBar(self.browserWizardInstallPage)
        self.browserWizardProgressBar.setObjectName(u"browserWizardProgressBar")
        self.browserWizardProgressBar.setMinimum(0)
        self.browserWizardProgressBar.setMaximum(100)
        self.browserWizardProgressBar.setValue(0)

        self.browserWizardInstallLayout.addWidget(self.browserWizardProgressBar)

        self.browserWizardProgressLabel = QLabel(self.browserWizardInstallPage)
        self.browserWizardProgressLabel.setObjectName(u"browserWizardProgressLabel")
        self.browserWizardProgressLabel.setWordWrap(True)

        self.browserWizardInstallLayout.addWidget(self.browserWizardProgressLabel)

        self.browserWizardInstallActions = QHBoxLayout()
        self.browserWizardInstallActions.setObjectName(u"browserWizardInstallActions")
        self.browserWizardFoldButton = QPushButton(self.browserWizardInstallPage)
        self.browserWizardFoldButton.setObjectName(u"browserWizardFoldButton")

        self.browserWizardInstallActions.addWidget(self.browserWizardFoldButton)

        self.browserWizardInstallSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.browserWizardInstallActions.addItem(self.browserWizardInstallSpacer)

        self.browserWizardDoneButton = QPushButton(self.browserWizardInstallPage)
        self.browserWizardDoneButton.setObjectName(u"browserWizardDoneButton")

        self.browserWizardInstallActions.addWidget(self.browserWizardDoneButton)


        self.browserWizardInstallLayout.addLayout(self.browserWizardInstallActions)

        self.browserWizardStack.addWidget(self.browserWizardInstallPage)

        self.browserGroupLayout.addWidget(self.browserWizardStack)

        self.browserTableTitleLabel = QLabel(self.browserGroupBox)
        self.browserTableTitleLabel.setObjectName(u"browserTableTitleLabel")
        self.browserTableTitleLabel.setWordWrap(True)

        self.browserGroupLayout.addWidget(self.browserTableTitleLabel)

        self.browserTable = QTableWidget(self.browserGroupBox)
        if (self.browserTable.columnCount() < 7):
            self.browserTable.setColumnCount(7)
        self.browserTable.setObjectName(u"browserTable")
        self.browserTable.setMinimumSize(QSize(0, 120))
        sizePolicy1.setHeightForWidth(self.browserTable.sizePolicy().hasHeightForWidth())
        self.browserTable.setSizePolicy(sizePolicy1)
        self.browserTable.setColumnCount(7)

        self.browserGroupLayout.addWidget(self.browserTable)

        self.browserShowPathCheckBox = QCheckBox(self.browserGroupBox)
        self.browserShowPathCheckBox.setObjectName(u"browserShowPathCheckBox")

        self.browserGroupLayout.addWidget(self.browserShowPathCheckBox)

        self.browserButtonsLayout = QHBoxLayout()
        self.browserButtonsLayout.setObjectName(u"browserButtonsLayout")
        self.browserRedetectButton = QPushButton(self.browserGroupBox)
        self.browserRedetectButton.setObjectName(u"browserRedetectButton")

        self.browserButtonsLayout.addWidget(self.browserRedetectButton)

        self.browserInstallButton = QPushButton(self.browserGroupBox)
        self.browserInstallButton.setObjectName(u"browserInstallButton")

        self.browserButtonsLayout.addWidget(self.browserInstallButton)

        self.browserPathButton = QPushButton(self.browserGroupBox)
        self.browserPathButton.setObjectName(u"browserPathButton")

        self.browserButtonsLayout.addWidget(self.browserPathButton)

        self.browserOpenDirButton = QPushButton(self.browserGroupBox)
        self.browserOpenDirButton.setObjectName(u"browserOpenDirButton")

        self.browserButtonsLayout.addWidget(self.browserOpenDirButton)

        self.browserProbeButton = QPushButton(self.browserGroupBox)
        self.browserProbeButton.setObjectName(u"browserProbeButton")

        self.browserButtonsLayout.addWidget(self.browserProbeButton)

        self.browserSetCurrentButton = QPushButton(self.browserGroupBox)
        self.browserSetCurrentButton.setObjectName(u"browserSetCurrentButton")

        self.browserButtonsLayout.addWidget(self.browserSetCurrentButton)

        self.browserCleanupButton = QPushButton(self.browserGroupBox)
        self.browserCleanupButton.setObjectName(u"browserCleanupButton")

        self.browserButtonsLayout.addWidget(self.browserCleanupButton)


        self.browserGroupLayout.addLayout(self.browserButtonsLayout)

        self.browserAdvancedLayout = QGridLayout()
        self.browserAdvancedLayout.setObjectName(u"browserAdvancedLayout")
        self.browserAdvancedLayout.setHorizontalSpacing(10)
        self.browserAdvancedLayout.setVerticalSpacing(8)
        self.browserMirrorLabel = QLabel(self.browserGroupBox)
        self.browserMirrorLabel.setObjectName(u"browserMirrorLabel")

        self.browserAdvancedLayout.addWidget(self.browserMirrorLabel, 0, 0, 1, 1)

        self.browserMirrorLineEdit = QLineEdit(self.browserGroupBox)
        self.browserMirrorLineEdit.setObjectName(u"browserMirrorLineEdit")

        self.browserAdvancedLayout.addWidget(self.browserMirrorLineEdit, 0, 1, 1, 3)

        self.browserDownloadProxyLabel = QLabel(self.browserGroupBox)
        self.browserDownloadProxyLabel.setObjectName(u"browserDownloadProxyLabel")

        self.browserAdvancedLayout.addWidget(self.browserDownloadProxyLabel, 1, 0, 1, 1)

        self.browserDownloadProxyComboBox = QComboBox(self.browserGroupBox)
        self.browserDownloadProxyComboBox.setObjectName(u"browserDownloadProxyComboBox")

        self.browserAdvancedLayout.addWidget(self.browserDownloadProxyComboBox, 1, 1, 1, 1)

        self.browserPinnedVersionLabel = QLabel(self.browserGroupBox)
        self.browserPinnedVersionLabel.setObjectName(u"browserPinnedVersionLabel")

        self.browserAdvancedLayout.addWidget(self.browserPinnedVersionLabel, 1, 2, 1, 1)

        self.browserPinnedVersionLineEdit = QLineEdit(self.browserGroupBox)
        self.browserPinnedVersionLineEdit.setObjectName(u"browserPinnedVersionLineEdit")

        self.browserAdvancedLayout.addWidget(self.browserPinnedVersionLineEdit, 1, 3, 1, 1)

        self.browserAutoInitLabel = QLabel(self.browserGroupBox)
        self.browserAutoInitLabel.setObjectName(u"browserAutoInitLabel")

        self.browserAdvancedLayout.addWidget(self.browserAutoInitLabel, 2, 0, 1, 1)

        self.browserAutoInitComboBox = QComboBox(self.browserGroupBox)
        self.browserAutoInitComboBox.setObjectName(u"browserAutoInitComboBox")

        self.browserAdvancedLayout.addWidget(self.browserAutoInitComboBox, 2, 1, 1, 1)


        self.browserGroupLayout.addLayout(self.browserAdvancedLayout)

        self.browserDiagnosticsLayout = QHBoxLayout()
        self.browserDiagnosticsLayout.setObjectName(u"browserDiagnosticsLayout")
        self.browserManifestCaptionLabel = QLabel(self.browserGroupBox)
        self.browserManifestCaptionLabel.setObjectName(u"browserManifestCaptionLabel")

        self.browserDiagnosticsLayout.addWidget(self.browserManifestCaptionLabel)

        self.browserManifestPathLabel = QLabel(self.browserGroupBox)
        self.browserManifestPathLabel.setObjectName(u"browserManifestPathLabel")

        self.browserDiagnosticsLayout.addWidget(self.browserManifestPathLabel)

        self.browserDiagnosticsSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.browserDiagnosticsLayout.addItem(self.browserDiagnosticsSpacer)

        self.browserOpenManifestButton = QPushButton(self.browserGroupBox)
        self.browserOpenManifestButton.setObjectName(u"browserOpenManifestButton")

        self.browserDiagnosticsLayout.addWidget(self.browserOpenManifestButton)

        self.browserCopyDiagnosticsButton = QPushButton(self.browserGroupBox)
        self.browserCopyDiagnosticsButton.setObjectName(u"browserCopyDiagnosticsButton")

        self.browserDiagnosticsLayout.addWidget(self.browserCopyDiagnosticsButton)


        self.browserGroupLayout.addLayout(self.browserDiagnosticsLayout)

        self.browserStatusLabel = QLabel(self.browserGroupBox)
        self.browserStatusLabel.setObjectName(u"browserStatusLabel")
        self.browserStatusLabel.setWordWrap(True)

        self.browserGroupLayout.addWidget(self.browserStatusLabel)


        self.settingsPageLayout.addWidget(self.browserGroupBox)

        self.openApiPageButton = QPushButton(self.settingsPage)
        self.openApiPageButton.setObjectName(u"openApiPageButton")

        self.settingsPageLayout.addWidget(self.openApiPageButton)

        self.settingsPageSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.settingsPageLayout.addItem(self.settingsPageSpacer)

        self.uiPageStack.addWidget(self.settingsPage)
        self.apiPage = QWidget()
        self.apiPage.setObjectName(u"apiPage")
        self.apiPageLayout = QVBoxLayout(self.apiPage)
        self.apiPageLayout.setSpacing(8)
        self.apiPageLayout.setObjectName(u"apiPageLayout")
        self.apiPageLayout.setContentsMargins(12, 12, 12, 12)
        self.apiPageTitleLabel = QLabel(self.apiPage)
        self.apiPageTitleLabel.setObjectName(u"apiPageTitleLabel")

        self.apiPageLayout.addWidget(self.apiPageTitleLabel)

        self.apiPageHintLabel = QLabel(self.apiPage)
        self.apiPageHintLabel.setObjectName(u"apiPageHintLabel")
        self.apiPageHintLabel.setWordWrap(True)

        self.apiPageLayout.addWidget(self.apiPageHintLabel)

        self.apiPageEmptyLabel = QLabel(self.apiPage)
        self.apiPageEmptyLabel.setObjectName(u"apiPageEmptyLabel")
        self.apiPageEmptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.apiPageLayout.addWidget(self.apiPageEmptyLabel)

        self.apiPageSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.apiPageLayout.addItem(self.apiPageSpacer)

        self.uiPageStack.addWidget(self.apiPage)

        self.bodyLayout.addWidget(self.uiPageStack)

        self.uiDetailDock = QDockWidget(Widget)
        self.uiDetailDock.setObjectName(u"uiDetailDock")
        self.uiDetailDock.setVisible(False)
        self.uiDetailDock.setMinimumSize(QSize(320, 0))
        self.uiDetailDock.setMaximumSize(QSize(380, 16777215))
        self.detailDockBody = QWidget()
        self.detailDockBody.setObjectName(u"detailDockBody")
        self.detailDockLayout = QVBoxLayout(self.detailDockBody)
        self.detailDockLayout.setSpacing(8)
        self.detailDockLayout.setObjectName(u"detailDockLayout")
        self.detailDockLayout.setContentsMargins(10, 10, 10, 10)
        self.detailTabBarLayout = QHBoxLayout()
        self.detailTabBarLayout.setSpacing(6)
        self.detailTabBarLayout.setObjectName(u"detailTabBarLayout")
        self.detailTabInfoButton = QPushButton(self.detailDockBody)
        self.detailTabInfoButton.setObjectName(u"detailTabInfoButton")
        self.detailTabInfoButton.setCheckable(True)
        self.detailTabInfoButton.setChecked(True)

        self.detailTabBarLayout.addWidget(self.detailTabInfoButton)

        self.detailTabEventsButton = QPushButton(self.detailDockBody)
        self.detailTabEventsButton.setObjectName(u"detailTabEventsButton")
        self.detailTabEventsButton.setCheckable(True)

        self.detailTabBarLayout.addWidget(self.detailTabEventsButton)

        self.detailTabResultButton = QPushButton(self.detailDockBody)
        self.detailTabResultButton.setObjectName(u"detailTabResultButton")
        self.detailTabResultButton.setCheckable(True)

        self.detailTabBarLayout.addWidget(self.detailTabResultButton)

        self.detailTabBarSpacer = QSpacerItem(40, 20, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.detailTabBarLayout.addItem(self.detailTabBarSpacer)

        self.detailCloseButton = QPushButton(self.detailDockBody)
        self.detailCloseButton.setObjectName(u"detailCloseButton")

        self.detailTabBarLayout.addWidget(self.detailCloseButton)


        self.detailDockLayout.addLayout(self.detailTabBarLayout)

        self.detailTabStack = QStackedWidget(self.detailDockBody)
        self.detailTabStack.setObjectName(u"detailTabStack")
        self.detailInfoPage = QWidget()
        self.detailInfoPage.setObjectName(u"detailInfoPage")
        self.detailInfoLayout = QGridLayout(self.detailInfoPage)
        self.detailInfoLayout.setObjectName(u"detailInfoLayout")
        self.detailInfoLayout.setHorizontalSpacing(8)
        self.detailInfoLayout.setVerticalSpacing(7)
        self.detailInfoLayout.setContentsMargins(0, 4, 0, 4)
        self.detailTaskCaptionLabel = QLabel(self.detailInfoPage)
        self.detailTaskCaptionLabel.setObjectName(u"detailTaskCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailTaskCaptionLabel, 0, 0, 1, 1)

        self.detailTaskIdLabel = QLabel(self.detailInfoPage)
        self.detailTaskIdLabel.setObjectName(u"detailTaskIdLabel")

        self.detailInfoLayout.addWidget(self.detailTaskIdLabel, 0, 1, 1, 1)

        self.detailStatusCaptionLabel = QLabel(self.detailInfoPage)
        self.detailStatusCaptionLabel.setObjectName(u"detailStatusCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailStatusCaptionLabel, 1, 0, 1, 1)

        self.detailStatusBadge = QLabel(self.detailInfoPage)
        self.detailStatusBadge.setObjectName(u"detailStatusBadge")
        sizePolicy2 = QSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        sizePolicy2.setHorizontalStretch(0)
        sizePolicy2.setVerticalStretch(0)
        sizePolicy2.setHeightForWidth(self.detailStatusBadge.sizePolicy().hasHeightForWidth())
        self.detailStatusBadge.setSizePolicy(sizePolicy2)
        self.detailStatusBadge.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)

        self.detailInfoLayout.addWidget(self.detailStatusBadge, 1, 1, 1, 1)

        self.detailTargetCaptionLabel = QLabel(self.detailInfoPage)
        self.detailTargetCaptionLabel.setObjectName(u"detailTargetCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailTargetCaptionLabel, 2, 0, 1, 1)

        self.detailTargetLabel = QLabel(self.detailInfoPage)
        self.detailTargetLabel.setObjectName(u"detailTargetLabel")
        self.detailTargetLabel.setWordWrap(True)

        self.detailInfoLayout.addWidget(self.detailTargetLabel, 2, 1, 1, 1)

        self.detailProgressCaptionLabel = QLabel(self.detailInfoPage)
        self.detailProgressCaptionLabel.setObjectName(u"detailProgressCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailProgressCaptionLabel, 3, 0, 1, 1)

        self.detailProgressLabel = QLabel(self.detailInfoPage)
        self.detailProgressLabel.setObjectName(u"detailProgressLabel")

        self.detailInfoLayout.addWidget(self.detailProgressLabel, 3, 1, 1, 1)

        self.detailExitIpCaptionLabel = QLabel(self.detailInfoPage)
        self.detailExitIpCaptionLabel.setObjectName(u"detailExitIpCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailExitIpCaptionLabel, 4, 0, 1, 1)

        self.detailExitIpLabel = QLabel(self.detailInfoPage)
        self.detailExitIpLabel.setObjectName(u"detailExitIpLabel")

        self.detailInfoLayout.addWidget(self.detailExitIpLabel, 4, 1, 1, 1)

        self.detailUserAgentCaptionLabel = QLabel(self.detailInfoPage)
        self.detailUserAgentCaptionLabel.setObjectName(u"detailUserAgentCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailUserAgentCaptionLabel, 5, 0, 1, 1)

        self.detailUserAgentLabel = QLabel(self.detailInfoPage)
        self.detailUserAgentLabel.setObjectName(u"detailUserAgentLabel")
        self.detailUserAgentLabel.setWordWrap(True)

        self.detailInfoLayout.addWidget(self.detailUserAgentLabel, 5, 1, 1, 1)

        self.detailDwellCaptionLabel = QLabel(self.detailInfoPage)
        self.detailDwellCaptionLabel.setObjectName(u"detailDwellCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailDwellCaptionLabel, 6, 0, 1, 1)

        self.detailDwellLabel = QLabel(self.detailInfoPage)
        self.detailDwellLabel.setObjectName(u"detailDwellLabel")

        self.detailInfoLayout.addWidget(self.detailDwellLabel, 6, 1, 1, 1)

        self.detailStartCaptionLabel = QLabel(self.detailInfoPage)
        self.detailStartCaptionLabel.setObjectName(u"detailStartCaptionLabel")

        self.detailInfoLayout.addWidget(self.detailStartCaptionLabel, 7, 0, 1, 1)

        self.detailStartTimeLabel = QLabel(self.detailInfoPage)
        self.detailStartTimeLabel.setObjectName(u"detailStartTimeLabel")

        self.detailInfoLayout.addWidget(self.detailStartTimeLabel, 7, 1, 1, 1)

        self.detailInfoSpacer = QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.detailInfoLayout.addItem(self.detailInfoSpacer, 8, 0, 1, 2)

        self.detailTabStack.addWidget(self.detailInfoPage)
        self.detailEventsPage = QWidget()
        self.detailEventsPage.setObjectName(u"detailEventsPage")
        self.detailEventsLayout = QVBoxLayout(self.detailEventsPage)
        self.detailEventsLayout.setSpacing(6)
        self.detailEventsLayout.setObjectName(u"detailEventsLayout")
        self.detailEventsLayout.setContentsMargins(0, 4, 0, 4)
        self.detailEventList = QListWidget(self.detailEventsPage)
        self.detailEventList.setObjectName(u"detailEventList")
        self.detailEventList.setFrameShape(QFrame.Shape.NoFrame)

        self.detailEventsLayout.addWidget(self.detailEventList)

        self.detailEventEmptyLabel = QLabel(self.detailEventsPage)
        self.detailEventEmptyLabel.setObjectName(u"detailEventEmptyLabel")
        self.detailEventEmptyLabel.setWordWrap(True)

        self.detailEventsLayout.addWidget(self.detailEventEmptyLabel)

        self.detailTabStack.addWidget(self.detailEventsPage)
        self.detailResultPage = QWidget()
        self.detailResultPage.setObjectName(u"detailResultPage")
        self.detailResultLayout = QVBoxLayout(self.detailResultPage)
        self.detailResultLayout.setSpacing(6)
        self.detailResultLayout.setObjectName(u"detailResultLayout")
        self.detailResultLayout.setContentsMargins(0, 4, 0, 4)
        self.detailResultView = QPlainTextEdit(self.detailResultPage)
        self.detailResultView.setObjectName(u"detailResultView")
        self.detailResultView.setReadOnly(True)

        self.detailResultLayout.addWidget(self.detailResultView)

        self.detailResultEmptyLabel = QLabel(self.detailResultPage)
        self.detailResultEmptyLabel.setObjectName(u"detailResultEmptyLabel")
        self.detailResultEmptyLabel.setWordWrap(True)

        self.detailResultLayout.addWidget(self.detailResultEmptyLabel)

        self.detailTabStack.addWidget(self.detailResultPage)

        self.detailDockLayout.addWidget(self.detailTabStack)

        self.uiDetailDock.setWidget(self.detailDockBody)

        self.bodyLayout.addWidget(self.uiDetailDock)


        self.shellLayout.addLayout(self.bodyLayout)


        self.retranslateUi(Widget)
        self._apply_generated_tooltips(Widget)

        self.uiPageStack.setCurrentIndex(0)
        self.configStackedWidget.setCurrentIndex(0)
        self.detailTabStack.setCurrentIndex(0)


        QMetaObject.connectSlotsByName(Widget)
    # setupUi

    def _apply_generated_tooltips(self, Widget):
        _translate = QCoreApplication.translate
        self.addTaskButton.setToolTip(_translate("Widget", '按当前配置添加任务到下方任务表格。', None))
        self.allowTestModeCheckBox.setToolTip(_translate("Widget", '停留为 0 的测试任务必须显式允许测试模式。', None))
        self.androidNumQSlider.setToolTip(_translate("Widget", '安卓设备 UA 占比，0 到 100%。', None))
        self.apiStatusBadge.setToolTip(_translate("Widget", 'API 服务状态；服务未启动时保持离线提示。', None))
        self.autoWindowCheckBox.setToolTip(_translate("Widget", '自动排列新打开的浏览器窗口位置。', None))
        self.brandLabel.setToolTip(_translate("Widget", '当前品牌；启动参数 select=2 时显示备用品牌。', None))
        self.browserHintLabel.setToolTip(_translate("Widget", '内核选择提示：不勾选为默认 Firefox（auto），勾选为 Chrome（chromium）；ini 显式写 firefox 时界面不勾选，并在本提示标注。', None))
        self.captchaCheckBox.setToolTip(_translate("Widget", '启用验证码自动处理。', None))
        self.captchaRateQSlider.setToolTip(_translate("Widget", '自动验证码处理触发比例，0 到 100%。', None))
        self.captchaReplyInputAbsorbCheckBox.setToolTip(_translate("Widget", '开启后 reply 类型验证码输入点击会吸附到页面可编辑输入框；默认关闭，避免验证码框加载前误吸附到聊天框。', None))
        self.chromeCheckBox.setToolTip(_translate("Widget", '勾选即使用系统 Chrome/Chromium，而不是默认 Firefox；勾选状态会写入 setting.ini，重启后保持。', None))
        self.configStackedWidget.setToolTip(_translate("Widget", '高级和简易配置页。', None))
        self.curlButton.setToolTip(_translate("Widget", '使用当前地址直接打开一次访问。', None))
        self.detailCloseButton.setToolTip(_translate("Widget", '收起右侧详情抽屉。', None))
        self.detailEventList.setToolTip(_translate("Widget", '事件流列表，按 seq 升序展示。', None))
        self.detailResultView.setToolTip(_translate("Widget", '任务结果文本。', None))
        self.detailTabEventsButton.setToolTip(_translate("Widget", '查看按 seq 去重后的事件流。', None))
        self.detailTabInfoButton.setToolTip(_translate("Widget", '查看当前任务的目标、进度、出口 IP 与 UA。', None))
        self.detailTabResultButton.setToolTip(_translate("Widget", '查看任务结果与码字链接。', None))
        self.devicePoolBadge.setToolTip(_translate("Widget", '设备池可用设备数量。', None))
        self.enNetTypeCheckBox.setToolTip(_translate("Widget", '自动设置网络类型相关字段。', None))
        self.gameModeCheckBox.setToolTip(_translate("Widget", '专注/无头模式，打开后使用 headless 并启用无头伪装。', None))
        self.highRemainLineEdit.setToolTip(_translate("Widget", '页面最大停留时间，单位秒。', None))
        self.highTaskTimeLineEdit.setToolTip(_translate("Widget", '两个任务之间的最大间隔，单位秒。', None))
        self.limitsHintLabel.setToolTip(_translate("Widget", '队列与并发说明。', None))
        self.lowRemainLineEdit.setToolTip(_translate("Widget", '页面最小停留时间，单位秒。', None))
        self.lowTaskTimeLineEdit.setToolTip(_translate("Widget", '两个任务之间的最小间隔，单位秒。', None))
        self.netTypeCheckBox.setToolTip(_translate("Widget", '勾选表示网络类型按 WiFi 处理。', None))
        self.noEditWechatVerCheckBox.setToolTip(_translate("Widget", '不自动改写微信版本字段。', None))
        self.noProxyCheckBox.setToolTip(_translate("Widget", '勾选后 Playwright 直连，不继承系统代理或环境变量代理。', None))
        self.openApiPageButton.setToolTip(_translate("Widget", '跳到 API 与 MCP 页面（第 7 页）。', None))
        self.openWrtCheckBox.setToolTip(_translate("Widget", '旧软路由功能开关；当前默认隐藏，保留兼容。', None))
        self.openWrtIDLineEdit.setToolTip(_translate("Widget", '旧软路由节点 ID，当前默认不展示。', None))
        self.openWrtIPLineEdit.setToolTip(_translate("Widget", '旧软路由 IP，当前默认不展示。', None))
        self.openWrtTextLineEdit.setToolTip(_translate("Widget", '旧软路由策略备注，当前默认不展示。', None))
        self.proxySelectCheckBox.setToolTip(_translate("Widget", '任务使用代理地址_2。', None))
        self.proxyUrl2LineEdit.setToolTip(_translate("Widget", '第二代理地址；勾选“使用第二代理”后任务会使用该代理。', None))
        self.proxyUrlLineEdit.setToolTip(_translate("Widget", '第一代理地址；未写协议时默认按 SOCKS5 处理，例如 127.0.0.1:1080。', None))
        self.queueBadge.setToolTip(_translate("Widget", '队列占用与并发上限。', None))
        self.randomCheckBox.setToolTip(_translate("Widget", '随机选择设备 UA 进行测试。', None))
        self.recordAutomationCheckBox.setToolTip(_translate("Widget", '仅在测试访问时启用：白屏结束后保存页面 DOM、截图和候选规则草稿到 automation_recordings 目录，便于人工补充自动化规则。', None))
        self.runValidationLabel.setToolTip(_translate("Widget", '参数校验提示：命中必填、互斥或停留为 0 时阻止运行。', None))
        self.scanHighLineEdit.setToolTip(_translate("Widget", '单个任务最多扫码/访问次数，只能输入数字。', None))
        self.scanLowLineEdit.setToolTip(_translate("Widget", '单个任务最少扫码/访问次数，只能输入数字。', None))
        self.scanModeComboBox.setToolTip(_translate("Widget", '选择访问模式：微信、浏览器或 QQ。', None))
        self.scanOneQSlider.setToolTip(_translate("Widget", '扫码一次任务占比，0 到 100%。', None))
        self.simpleAddTaskButton.setToolTip(_translate("Widget", '按简易模式配置添加任务。', None))
        self.simpleDeviceRatioSlider.setToolTip(_translate("Widget", '拖动设置设备比例：左侧为安卓，右侧自动补足为苹果。', None))
        self.simpleDeviceRatioValueLabel.setToolTip(_translate("Widget", '显示当前设备比例，两个比例自动相加为 1。', None))
        self.simpleDwellLongMaxLineEdit.setToolTip(_translate("Widget", '停留 11-N 秒中的最大 N。', None))
        self.simpleDwellRatioSlider.setToolTip(_translate("Widget", '拖动设置停留比例：左侧为停留 3-10 秒，右侧自动补足为停留 11-N 秒。', None))
        self.simpleDwellRatioValueLabel.setToolTip(_translate("Widget", '显示当前停留比例，两个比例自动相加为 1。', None))
        self.simpleGameModeCheckBox.setToolTip(_translate("Widget", '简易模式专注模式。', None))
        self.simpleMaxIntervalMaxLineEdit.setToolTip(_translate("Widget", '最大任务间隔区间的结束秒数。', None))
        self.simpleMaxIntervalMinLineEdit.setToolTip(_translate("Widget", '最大任务间隔区间的起始秒数。', None))
        self.simpleMinIntervalMaxLineEdit.setToolTip(_translate("Widget", '最小任务间隔区间的结束秒数。', None))
        self.simpleMinIntervalMinLineEdit.setToolTip(_translate("Widget", '最小任务间隔区间的起始秒数。', None))
        self.simpleMoreToggleButton.setToolTip(_translate("Widget", '展开比例分配与更多设置；默认收起保证首屏 6 个参数。', None))
        self.simpleNoProxyCheckBox.setToolTip(_translate("Widget", '勾选后简易模式任务全部直连，不使用普通代理或流量代理。', None))
        self.simpleProxyRatioSlider.setToolTip(_translate("Widget", '拖动设置代理比例：左侧为流量代理并自动设置网络类型，右侧自动补足为普通代理/WiFi。', None))
        self.simpleProxyRatioValueLabel.setToolTip(_translate("Widget", '显示当前代理比例，两个比例自动相加为 1。', None))
        self.simpleProxyUrl2LineEdit.setToolTip(_translate("Widget", '简易模式流量代理；流量任务使用第二代理并自动设置网络类型。', None))
        self.simpleProxyUrlLineEdit.setToolTip(_translate("Widget", '简易模式普通代理；普通代理任务按 WiFi 网络类型执行。', None))
        self.simpleScanModeComboBox.setToolTip(_translate("Widget", '简易模式访问模式：QQ、微信、浏览器。', None))
        self.simpleScanMultiMaxLineEdit.setToolTip(_translate("Widget", '扫码 3-N 次中的最大 N。', None))
        self.simpleScanRatioSlider.setToolTip(_translate("Widget", '拖动设置扫码比例：左侧为扫码 1-2 次，右侧自动补足为扫码 3-N 次。', None))
        self.simpleScanRatioValueLabel.setToolTip(_translate("Widget", '显示当前扫码比例，两个比例自动相加为 1。', None))
        self.simpleTagLineEdit.setToolTip(_translate("Widget", '简易模式窗口标识。', None))
        self.simpleTaskCountLineEdit.setToolTip(_translate("Widget", '简易模式执行数量。', None))
        self.simpleTaskIntervalRatioSlider.setToolTip(_translate("Widget", '拖动设置任务间隔比例：左侧为最小任务间隔区间，右侧自动补足为最大任务间隔区间。', None))
        self.simpleTaskIntervalRatioValueLabel.setToolTip(_translate("Widget", '显示当前任务间隔比例，两个比例自动相加为 1。', None))
        self.simpleUrlLineEdit.setToolTip(_translate("Widget", '简易模式目标地址，同步到目标地址。', None))
        self.simulateClickCheckBox.setToolTip(_translate("Widget", '启用后页面停留时间达到 7 秒会先滑动到底部，再用 AI 视觉自动点击。', None))
        self.simulateClickRateQSlider.setToolTip(_translate("Widget", '自动点击触发比例，0 到 100%。', None))
        self.tableWidget.setToolTip(_translate("Widget", '任务列表，可右键操作任务。', None))
        self.tagLineEdit.setToolTip(_translate("Widget", '窗口标识，用于区分不同任务窗口。', None))
        self.taskCountLineEdit.setToolTip(_translate("Widget", '本次添加的任务数量，只能输入数字。', None))
        self.taskEmptyState.setToolTip(_translate("Widget", '还没有任务时的空状态提示。', None))
        self.taskSummaryLabel.setToolTip(_translate("Widget", '任务总数与运行 / 成功 / 失败计数。', None))
        self.taskTableWidget.setToolTip(_translate("Widget", '任务概览表：任务 / 状态 / 进度 / 出口IP / UA / 停留。', None))
        self.test2Button.setToolTip(_translate("Widget", '检测第二代理是否可以连通当前目标地址。', None))
        self.testButton.setToolTip(_translate("Widget", '检测第一代理是否可以连通当前目标地址。', None))
        self.topPreviewButton.setToolTip(_translate("Widget", '预演：只校验参数并给出摘要，不启动浏览器。', None))
        self.topRunButton.setToolTip(_translate("Widget", '按当前参数添加任务并开始执行。', None))
        self.uiDetailDock.setToolTip(_translate("Widget", '任务详情抽屉：详情 / 事件 / 结果三个 tab。', None))
        self.uiModeComboBox.setToolTip(_translate("Widget", '切换高级/简易模式；高级保留全部参数，简易只显示 6 个常用参数。', None))
        self.uiNavList.setToolTip(_translate("Widget", '一级导航：运行台 / 任务 / 设备池 / 代理 / 日志 / 设置。', None))
        self.uiPageStack.setToolTip(_translate("Widget", '页面容器：7 页，最后一页为 API 与 MCP。', None))
        self.urlLineEdit.setToolTip(_translate("Widget", '需要访问的目标链接，支持 http/https。', None))
    def retranslateUi(self, Widget):
        Widget.setWindowTitle(QCoreApplication.translate("Widget", u"SCOPE \u5de1\u754c", None))
        self.brandLabel.setText(QCoreApplication.translate("Widget", u"SCOPE", None))
        self.apiStatusBadge.setText(QCoreApplication.translate("Widget", u"API \u5728\u7ebf", None))
        self.devicePoolBadge.setText(QCoreApplication.translate("Widget", u"\u8bbe\u5907\u6c60 0", None))
        self.queueBadge.setText(QCoreApplication.translate("Widget", u"\u961f\u5217 0/2", None))
        self.browserHintLabel.setText(QCoreApplication.translate("Widget", u"\u9ed8\u8ba4 Firefox\uff08\u5f53\u524d\u53ef\u7528\uff09", None))
        self.modeSwitchLabel.setText(QCoreApplication.translate("Widget", u"\u754c\u9762\u6a21\u5f0f", None))
        self.topPreviewButton.setText(QCoreApplication.translate("Widget", u"\u9884\u6f14", None))
        self.topRunButton.setText(QCoreApplication.translate("Widget", u"\u8fd0\u884c\u4efb\u52a1", None))

        __sortingEnabled = self.uiNavList.isSortingEnabled()
        self.uiNavList.setSortingEnabled(False)
        ___qlistwidgetitem = self.uiNavList.item(0)
        ___qlistwidgetitem.setText(QCoreApplication.translate("Widget", u"\u8fd0\u884c", None));
        ___qlistwidgetitem1 = self.uiNavList.item(1)
        ___qlistwidgetitem1.setText(QCoreApplication.translate("Widget", u"\u4efb\u52a1", None));
        ___qlistwidgetitem2 = self.uiNavList.item(2)
        ___qlistwidgetitem2.setText(QCoreApplication.translate("Widget", u"\u8bbe\u5907", None));
        ___qlistwidgetitem3 = self.uiNavList.item(3)
        ___qlistwidgetitem3.setText(QCoreApplication.translate("Widget", u"\u4ee3\u7406", None));
        ___qlistwidgetitem4 = self.uiNavList.item(4)
        ___qlistwidgetitem4.setText(QCoreApplication.translate("Widget", u"\u65e5\u5fd7", None));
        ___qlistwidgetitem5 = self.uiNavList.item(5)
        ___qlistwidgetitem5.setText(QCoreApplication.translate("Widget", u"\u8bbe\u7f6e", None));
        self.uiNavList.setSortingEnabled(__sortingEnabled)

        self.navFooterLabel.setText(QCoreApplication.translate("Widget", u"?", None))
        self.accessGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u8bbf\u95ee\u4e0e\u4ee3\u7406", None))
        self.urlLabel.setText(QCoreApplication.translate("Widget", u"\u8bbf\u95ee\u5730\u5740", None))
        self.urlLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"https://...", None))
        self.curlButton.setText(QCoreApplication.translate("Widget", u"\u8bbf\u95ee", None))
        self.proxyUrlLabel.setText(QCoreApplication.translate("Widget", u"\u666e\u901a\u4ee3\u7406", None))
        self.proxyUrlLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"ip:port / socks5://...", None))
        self.testButton.setText(QCoreApplication.translate("Widget", u"\u68c0\u6d4b\u53ef\u7528", None))
        self.proxyUrl2Label.setText(QCoreApplication.translate("Widget", u"\u6d41\u91cf\u4ee3\u7406", None))
        self.proxyUrl2LineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u53ef\u9009\u6d41\u91cf\u4ee3\u7406", None))
        self.test2Button.setText(QCoreApplication.translate("Widget", u"\u68c0\u6d4b\u53ef\u7528", None))
        self.noProxyCheckBox.setText(QCoreApplication.translate("Widget", u"\u4e0d\u4f7f\u7528\u4ee3\u7406", None))
        self.runtimeGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u4efb\u52a1\u53c2\u6570", None))
        self.scanCountLable.setText(QCoreApplication.translate("Widget", u"\u626b\u7801\u6b21\u6570", None))
        self.overLabel.setText(QCoreApplication.translate("Widget", u"\u5230", None))
        self.cTimeLabel.setText(QCoreApplication.translate("Widget", u"\u6b21", None))
        self.lowRemainLabel.setText(QCoreApplication.translate("Widget", u"\u505c\u7559", None))
        self.overLabel2.setText(QCoreApplication.translate("Widget", u"\u5230", None))
        self.secondLabel.setText(QCoreApplication.translate("Widget", u"\u79d2", None))
        self.intervalGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u95f4\u9694\u4e0e\u6b21\u6570", None))
        self.lowTaskRemainLabel.setText(QCoreApplication.translate("Widget", u"\u6700\u5c0f\u95f4\u9694", None))
        self.secondLabel3.setText(QCoreApplication.translate("Widget", u"\u79d2", None))
        self.highTaskRemainLabel.setText(QCoreApplication.translate("Widget", u"\u6700\u5927\u95f4\u9694", None))
        self.secondLabel2.setText(QCoreApplication.translate("Widget", u"\u79d2", None))
        self.countLabel.setText(QCoreApplication.translate("Widget", u"\u6267\u884c\u6b21\u6570", None))
        self.numLable.setText(QCoreApplication.translate("Widget", u"\u4e2a", None))
        self.ratioGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u6bd4\u4f8b\u4e0e\u8bbe\u5907", None))
        self.scanOneLabel.setText(QCoreApplication.translate("Widget", u"\u626b\u7801\u4e00\u6b21", None))
        self.scanOneCountLabel.setText(QCoreApplication.translate("Widget", u"0%", None))
        self.androidCountLabel.setText(QCoreApplication.translate("Widget", u"\u5b89\u5353\u6bd4\u4f8b", None))
        self.androidDeviceConutLabel.setText(QCoreApplication.translate("Widget", u"0%", None))
        self.randomCheckBox.setText(QCoreApplication.translate("Widget", u"\u968f\u673aUA\u6d4b\u8bd5", None))
        self.envGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u8bbe\u5907\u4e0e\u73af\u5883", None))
        self.scanModeLabel.setText(QCoreApplication.translate("Widget", u"\u8bbf\u95ee\u6a21\u5f0f", None))
        self.autoWindowCheckBox.setText(QCoreApplication.translate("Widget", u"\u7a97\u53e3\u81ea\u52a8\u6392\u5e8f", None))
        self.chromeCheckBox.setText(QCoreApplication.translate("Widget", u"\u4f7f\u7528 Chrome\uff08\u9ed8\u8ba4 Firefox\uff09", None))
        self.noEditWechatVerCheckBox.setText(QCoreApplication.translate("Widget", u"\u4e0d\u4fee\u6539\u5fae\u4fe1\u7248\u672c", None))
        self.networkGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u7f51\u7edc\u4e0e\u4ee3\u7406\u7b56\u7565", None))
        self.netTypeCheckBox.setText(QCoreApplication.translate("Widget", u"\u7f51\u7edc\u7c7b\u578b\uff1aWiFi", None))
        self.enNetTypeCheckBox.setText(QCoreApplication.translate("Widget", u"\u81ea\u52a8\u8bbe\u7f6e\u7f51\u7edc\u7c7b\u578b", None))
        self.proxySelectCheckBox.setText(QCoreApplication.translate("Widget", u"\u4f7f\u7528\u7b2c\u4e8c\u4ee3\u7406", None))
        self.gameModeCheckBox.setText(QCoreApplication.translate("Widget", u"\u4e13\u6ce8\u6a21\u5f0f", None))
        self.autoReplyGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u81ea\u52a8\u5316", None))
        self.captchaCheckBox.setText(QCoreApplication.translate("Widget", u"\u81ea\u52a8\u9a8c\u8bc1\u7801", None))
        self.captchaRateTitleLabel.setText(QCoreApplication.translate("Widget", u"\u9a8c\u8bc1\u7801\u6bd4\u4f8b", None))
        self.captchaRateLabel.setText(QCoreApplication.translate("Widget", u"100%", None))
        self.captchaReplyInputAbsorbCheckBox.setText(QCoreApplication.translate("Widget", u"\u9a8c\u8bc1\u7801\u8f93\u5165\u5438\u9644", None))
        self.simulateClickCheckBox.setText(QCoreApplication.translate("Widget", u"\u81ea\u52a8\u70b9\u51fb", None))
        self.simulateClickRateTitleLabel.setText(QCoreApplication.translate("Widget", u"\u70b9\u51fb\u6bd4\u4f8b", None))
        self.simulateClickRateLabel.setText(QCoreApplication.translate("Widget", u"100%", None))
        self.limitsGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u6807\u8bc6\u4e0e\u9650\u5236", None))
        self.windowTextLabel.setText(QCoreApplication.translate("Widget", u"\u7a97\u53e3\u6807\u8bc6", None))
        self.allowTestModeCheckBox.setText(QCoreApplication.translate("Widget", u"\u5141\u8bb8\u6d4b\u8bd5\u6a21\u5f0f\uff08\u505c\u7559\u4e3a 0 \u65f6\u5fc5\u9009\uff09", None))
        self.recordAutomationCheckBox.setText(QCoreApplication.translate("Widget", u"\u5f55\u5236\u89c4\u5219\u8349\u7a3f", None))
        self.limitsHintLabel.setText(QCoreApplication.translate("Widget", u"\u5e76\u53d1 2 \u00b7 \u961f\u5217\u4e0d\u9650 \u00b7 \u4ea7\u7269\u843d task_num", None))
        self.openWrtGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u8f6f\u8def\u7531\uff08\u9ad8\u7ea7\uff0c\u53ef\u5ffd\u7565\uff09", None))
        self.openWrtCheckBox.setText(QCoreApplication.translate("Widget", u"\u4f7f\u7528\u8f6f\u8def\u7531", None))
        self.openWrtIPLabel.setText(QCoreApplication.translate("Widget", u"\u8def\u7531IP", None))
        self.openWrtTextLabel.setText(QCoreApplication.translate("Widget", u"\u7b56\u7565\u5907\u6ce8", None))
        self.openWrtIDLabel.setText(QCoreApplication.translate("Widget", u"\u8282\u70b9ID", None))
        self.simpleHeadLabel.setText(QCoreApplication.translate("Widget", u"\u7b80\u6613\u8fd0\u884c\u53f0 \u00b7 6 \u4e2a\u5e38\u7528\u53c2\u6570", None))
        self.simpleMoreToggleButton.setText(QCoreApplication.translate("Widget", u"\u66f4\u591a\u53c2\u6570", None))
        self.simpleRunGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u5e38\u7528\u53c2\u6570", None))
        self.simpleUrlLabel.setText(QCoreApplication.translate("Widget", u"\u76ee\u6807\u5730\u5740", None))
        self.simpleUrlLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"https://...", None))
        self.simpleScanModeLabel.setText(QCoreApplication.translate("Widget", u"\u8bbf\u95ee\u6a21\u5f0f", None))
        self.simpleTaskCountLabel.setText(QCoreApplication.translate("Widget", u"\u6267\u884c\u6570\u91cf", None))
        self.simpleScanRatioLabel.setText(QCoreApplication.translate("Widget", u"\u626b\u7801\u4e0a\u9650", None))
        self.simpleScanMultiMaxLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"N", None))
        self.simpleDwellRatioLabel.setText(QCoreApplication.translate("Widget", u"\u505c\u7559\u4e0a\u9650", None))
        self.simpleDwellLongMaxLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"N", None))
        self.simpleProxyUrlLabel.setText(QCoreApplication.translate("Widget", u"\u666e\u901a\u4ee3\u7406", None))
        self.simpleProxyUrlLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u666e\u901a\u4ee3\u7406 / WiFi \u4efb\u52a1", None))
        self.simpleAddTaskButton.setText(QCoreApplication.translate("Widget", u"\u6dfb\u52a0\u4efb\u52a1", None))
        self.simpleAccessGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u66f4\u591a\u8bbe\u7f6e", None))
        self.simpleProxyUrl2Label.setText(QCoreApplication.translate("Widget", u"\u6d41\u91cf\u4ee3\u7406", None))
        self.simpleProxyUrl2LineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u6d41\u91cf\u4ee3\u7406 / \u81ea\u52a8\u7f51\u7edc\u7c7b\u578b", None))
        self.simpleTagLabel.setText(QCoreApplication.translate("Widget", u"\u7a97\u53e3\u6807\u8bc6", None))
        self.simpleGameModeCheckBox.setText(QCoreApplication.translate("Widget", u"\u4e13\u6ce8\u6a21\u5f0f", None))
        self.simpleNoProxyCheckBox.setText(QCoreApplication.translate("Widget", u"\u4e0d\u4f7f\u7528\u4ee3\u7406", None))
        self.simpleRatioGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u6bd4\u4f8b\u5206\u914d", None))
        self.simpleScanRatioTitleLabel.setText(QCoreApplication.translate("Widget", u"\u626b\u7801", None))
        self.simpleScanRatioValueLabel.setText(QCoreApplication.translate("Widget", u"1-2\u6b21 50% / 3-N\u6b21 50%", None))
        self.simpleDwellRatioTitleLabel.setText(QCoreApplication.translate("Widget", u"\u505c\u7559", None))
        self.simpleDwellRatioValueLabel.setText(QCoreApplication.translate("Widget", u"3-10\u79d2 50% / 11-N\u79d2 50%", None))
        self.simpleDeviceRatioLabel.setText(QCoreApplication.translate("Widget", u"\u8bbe\u5907", None))
        self.simpleDeviceRatioValueLabel.setText(QCoreApplication.translate("Widget", u"\u5b89\u5353 70% / \u82f9\u679c 30%", None))
        self.simpleProxyRatioLabel.setText(QCoreApplication.translate("Widget", u"\u4ee3\u7406", None))
        self.simpleProxyRatioValueLabel.setText(QCoreApplication.translate("Widget", u"\u6d41\u91cf 30% / \u666e\u901a\u4ee3\u7406 70%", None))
        self.simpleTaskIntervalRatioLabel.setText(QCoreApplication.translate("Widget", u"\u4efb\u52a1\u95f4\u9694", None))
        self.simpleTaskIntervalRatioValueLabel.setText(QCoreApplication.translate("Widget", u"\u6700\u5c0f\u95f4\u9694 50% / \u6700\u5927\u95f4\u9694 50%", None))
        self.simpleIntervalRangeLabel.setText(QCoreApplication.translate("Widget", u"\u95f4\u9694\u533a\u95f4", None))
        self.simpleMinIntervalMinLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u5c0f\u8d77", None))
        self.simpleMinIntervalMaxLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u5c0f\u6b62", None))
        self.simpleMaxIntervalMinLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u5927\u8d77", None))
        self.simpleMaxIntervalMaxLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u5927\u6b62", None))
        self.runValidationLabel.setText("")
        self.runModeHintLabel.setText(QCoreApplication.translate("Widget", u"\u9ad8\u7ea7\u53c2\u6570 \u00b7 8 \u7ec4", None))
        self.addTaskButton.setText(QCoreApplication.translate("Widget", u"\u6dfb\u52a0\u4efb\u52a1", None))
        self.taskSectionTitleLabel.setText(QCoreApplication.translate("Widget", u"\u4efb\u52a1\u961f\u5217", None))
        self.taskSummaryLabel.setText(QCoreApplication.translate("Widget", u"0 \u6761\u4efb\u52a1", None))
        self.taskEmptyState.setText(QCoreApplication.translate("Widget", u"\u8fd8\u6ca1\u6709\u4efb\u52a1 \u00b7 \u586b\u597d\u76ee\u6807\u5730\u5740\u540e\u70b9\u300c\u6dfb\u52a0\u4efb\u52a1\u300d", None))
        self.tasksPageTitleLabel.setText(QCoreApplication.translate("Widget", u"\u4efb\u52a1\u660e\u7ec6", None))
        self.tasksPageHintLabel.setText(QCoreApplication.translate("Widget", u"\u4fdd\u7559\u539f\u6709 14 \u5217\u660e\u7ec6\uff1a\u626b\u7801\u6b21\u6570\u3001\u505c\u7559\u3001\u95f4\u9694\u3001\u6210\u529f/\u5931\u8d25\u8ba1\u6570\u4e0e\u4ee3\u7406\u72b6\u6001\u3002", None))
        self.devicesPageTitleLabel.setText(QCoreApplication.translate("Widget", u"\u8bbe\u5907\u6c60", None))
        self.devicesPageHintLabel.setText(QCoreApplication.translate("Widget", u"\u56db\u6a21\u5f0f\u8bbe\u5907\u6570\u91cf\u3001Android/iPhone \u6bd4\u4f8b\u4e0e UA \u9884\u6f14\uff08\u540e\u7eed\u7248\u672c\u63a5\u5165 /devices/stats\uff09\u3002", None))
        self.devicesPageEmptyLabel.setText(QCoreApplication.translate("Widget", u"\u8bbe\u5907\u6c60\u9875\u9762\u5360\u4f4d \u00b7 \u7edf\u8ba1\u63a5\u53e3\u63a5\u5165\u540e\u663e\u793a\u5206\u5e03", None))
        self.proxiesPageTitleLabel.setText(QCoreApplication.translate("Widget", u"\u4ee3\u7406", None))
        self.proxiesPageHintLabel.setText(QCoreApplication.translate("Widget", u"\u5355\u70b9\u8fde\u901a\u6d4b\u8bd5\u3001\u51fa\u53e3 IP \u4e0e\u5ef6\u8fdf\uff08\u590d\u7528 /proxies/test\uff09\u3002", None))
        self.proxiesPageEmptyLabel.setText(QCoreApplication.translate("Widget", u"\u4ee3\u7406\u9875\u9762\u5360\u4f4d \u00b7 \u8fde\u901a\u6d4b\u8bd5\u63a5\u5165\u540e\u663e\u793a\u51fa\u53e3 IP", None))
        self.logsPageTitleLabel.setText(QCoreApplication.translate("Widget", u"\u65e5\u5fd7\u4e0e\u4ea7\u7269", None))
        self.logsPageHintLabel.setText(QCoreApplication.translate("Widget", u"\u4efb\u52a1\u7ea7\u65e5\u5fd7\u3001\u62a5\u544a JSON\u3001\u622a\u56fe\u4e0e\u4e0b\u8f7d\uff08\u590d\u7528 /artifacts/{id}\uff09\u3002", None))
        self.logsPageEmptyLabel.setText(QCoreApplication.translate("Widget", u"\u65e5\u5fd7\u9875\u9762\u5360\u4f4d \u00b7 \u4efb\u52a1\u4ea7\u7269\u63a5\u5165\u540e\u5728\u6b64\u5217\u51fa", None))
        self.settingsPageTitleLabel.setText(QCoreApplication.translate("Widget", u"\u8bbe\u7f6e", None))
        self.settingsPageHintLabel.setText(QCoreApplication.translate("Widget", u"\u4e3b\u9898\u8ddf\u968f\u7cfb\u7edf\u3001\u53ea\u8bfb\u914d\u7f6e\u4e0e\u80fd\u529b\u5f00\u5173\uff08\u590d\u7528 /config\u3001/capabilities\uff09\uff1b\u6d4f\u89c8\u5668\u5185\u6838\u5728\u4e0b\u65b9\u4e00\u952e\u521d\u59cb\u5316\u3002", None))
        self.browserGroupBox.setTitle(QCoreApplication.translate("Widget", u"\u6d4f\u89c8\u5668\u5185\u6838", None))
        self.browserWizardTitleLabel.setText(QCoreApplication.translate("Widget", u"\u521d\u59cb\u5316\u5411\u5bfc\uff1a1 \u68c0\u6d4b \u2192 2 \u9009\u62e9 \u2192 3 \u6267\u884c", None))
        self.browserWizardHintLabel.setText(QCoreApplication.translate("Widget", u"Firefox \u5185\u6838\u53ea\u8ba4\u5e94\u7528\u6258\u7ba1\u7684 Playwright \u4e13\u7528\u6784\u5efa\uff1b\u60f3\u7528\u81ea\u5df1\u88c5\u7684\u6d4f\u89c8\u5668\u8bf7\u9009 Chrome / Chromium / Edge\u3002", None))
        self.browserWizardChromiumCardLabel.setText(QCoreApplication.translate("Widget", u"Chrome / Chromium\uff1a\u672a\u68c0\u6d4b", None))
        self.browserWizardFirefoxCardLabel.setText(QCoreApplication.translate("Widget", u"Firefox\uff1a\u672a\u68c0\u6d4b", None))
        self.browserWizardDetectHintLabel.setText(QCoreApplication.translate("Widget", u"\u68c0\u6d4b\u7ed3\u679c\uff1a\u6bcf\u4e2a\u5019\u9009\u4e00\u884c\uff0c\u72b6\u6001\u5217\u4f1a\u663e\u793a\u300c\u8b66\u544a\u300d\u4e0e\u539f\u56e0\uff08\u4f8b\u5982\u5e26\u9694\u79bb\u4f4d\u3001Edge \u6307\u7eb9\u5dee\u5f02\uff09\u3002", None))
        self.browserWizardRescanButton.setText(QCoreApplication.translate("Widget", u"\u91cd\u65b0\u68c0\u6d4b", None))
        self.browserWizardNextButton.setText(QCoreApplication.translate("Widget", u"\u4e0b\u4e00\u6b65\uff1a\u9009\u62e9\u5185\u6838", None))
        self.browserWizardChooseHintLabel.setText(QCoreApplication.translate("Widget", u"\u63a8\u8350\u4e0b\u8f7d\u6258\u7ba1 Firefox\uff08\u7ea6 90MB\uff09\uff0c\u4fdd\u6301\u73b0\u6709\u6307\u7eb9\u53e3\u5f84\uff1b\u68c0\u6d4b\u5230\u7cfb\u7edf Chrome \u65f6\u4e5f\u53ef\u4ee5\u76f4\u63a5\u4f7f\u7528\u5b83\u3002", None))
        self.browserWizardManagedRadio.setText(QCoreApplication.translate("Widget", u"\u4e0b\u8f7d\u6258\u7ba1 Firefox\uff08\u63a8\u8350 \u00b7 \u7ea6 90MB\uff09", None))
        self.browserWizardSystemRadio.setText(QCoreApplication.translate("Widget", u"\u4f7f\u7528\u6211\u81ea\u5df1\u7684 Chrome\uff08\u4ec5\u68c0\u6d4b\u5230\u7cfb\u7edf Chrome \u65f6\u53ef\u7528\uff09", None))
        self.browserWizardSkipRadio.setText(QCoreApplication.translate("Widget", u"\u5148\u8df3\u8fc7\uff08\u5e94\u7528\u53ef\u542f\u52a8\uff0c\u4efb\u52a1\u524d\u518d\u63d0\u793a\uff09", None))
        self.browserWizardBackButton.setText(QCoreApplication.translate("Widget", u"\u4e0a\u4e00\u6b65", None))
        self.browserWizardSkipButton.setText(QCoreApplication.translate("Widget", u"\u5148\u8df3\u8fc7", None))
        self.browserWizardInstallButton.setText(QCoreApplication.translate("Widget", u"\u5f00\u59cb\u521d\u59cb\u5316", None))
        self.browserWizardProgressLabel.setText(QCoreApplication.translate("Widget", u"\u7b49\u5f85\u5f00\u59cb", None))
        self.browserWizardFoldButton.setText(QCoreApplication.translate("Widget", u"\u6298\u53e0\u5230\u540e\u53f0", None))
        self.browserWizardDoneButton.setText(QCoreApplication.translate("Widget", u"\u5b8c\u6210", None))
        self.browserTableTitleLabel.setText(QCoreApplication.translate("Widget", u"\u5df2\u68c0\u6d4b\u5230\u7684\u5185\u6838\uff08\u5f15\u64ce / \u6765\u6e90 / \u7248\u672c / \u67b6\u6784 / \u8def\u5f84 / \u72b6\u6001 / \u6700\u8fd1\u6821\u9a8c\uff09", None))
        self.browserShowPathCheckBox.setText(QCoreApplication.translate("Widget", u"\u663e\u793a\u5b8c\u6574\u8def\u5f84", None))
        self.browserRedetectButton.setText(QCoreApplication.translate("Widget", u"\u91cd\u65b0\u68c0\u6d4b", None))
        self.browserInstallButton.setText(QCoreApplication.translate("Widget", u"\u4e0b\u8f7d\u6216\u66f4\u65b0", None))
        self.browserPathButton.setText(QCoreApplication.translate("Widget", u"\u6307\u5b9a\u8def\u5f84\u2026", None))
        self.browserOpenDirButton.setText(QCoreApplication.translate("Widget", u"\u6253\u5f00\u6240\u5728\u76ee\u5f55", None))
        self.browserProbeButton.setText(QCoreApplication.translate("Widget", u"\u8fd0\u884c\u63a2\u9488", None))
        self.browserSetCurrentButton.setText(QCoreApplication.translate("Widget", u"\u8bbe\u4e3a\u5f53\u524d", None))
        self.browserCleanupButton.setText(QCoreApplication.translate("Widget", u"\u6e05\u7406\u65e7\u7248\u672c", None))
        self.browserMirrorLabel.setText(QCoreApplication.translate("Widget", u"\u955c\u50cf\u5730\u5740", None))
        self.browserMirrorLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"https://\u955c\u50cf\u524d\u7f00\uff08\u7559\u7a7a = \u5b98\u65b9\u6e90\uff09", None))
        self.browserDownloadProxyLabel.setText(QCoreApplication.translate("Widget", u"\u4e0b\u8f7d\u4ee3\u7406", None))
        self.browserPinnedVersionLabel.setText(QCoreApplication.translate("Widget", u"\u9489\u7248\u7248\u672c", None))
        self.browserPinnedVersionLineEdit.setPlaceholderText(QCoreApplication.translate("Widget", u"\u7559\u7a7a = \u5df2\u88c5\u6700\u9ad8", None))
        self.browserAutoInitLabel.setText(QCoreApplication.translate("Widget", u"\u81ea\u52a8\u521d\u59cb\u5316", None))
        self.browserManifestCaptionLabel.setText(QCoreApplication.translate("Widget", u"manifest\uff1a", None))
        self.browserManifestPathLabel.setText(QCoreApplication.translate("Widget", u"\u672a\u5b9a\u4f4d", None))
        self.browserOpenManifestButton.setText(QCoreApplication.translate("Widget", u"\u6253\u5f00 manifest", None))
        self.browserCopyDiagnosticsButton.setText(QCoreApplication.translate("Widget", u"\u590d\u5236\u8bca\u65ad\u4fe1\u606f", None))
        self.browserStatusLabel.setText(QCoreApplication.translate("Widget", u"\u5c1a\u672a\u68c0\u6d4b\u672c\u673a\u5185\u6838", None))
        self.openApiPageButton.setText(QCoreApplication.translate("Widget", u"\u67e5\u770b API \u4e0e MCP", None))
        self.apiPageTitleLabel.setText(QCoreApplication.translate("Widget", u"API \u4e0e MCP", None))
        self.apiPageHintLabel.setText(QCoreApplication.translate("Widget", u"\u670d\u52a1\u72b6\u6001\u3001token \u63d0\u793a\u300110 \u4e2a MCP \u5de5\u5177\u4e0e\u5192\u70df\u547d\u4ee4\uff08\u590d\u7528 /healthz\u3001/tools.json\uff09\u3002", None))
        self.apiPageEmptyLabel.setText(QCoreApplication.translate("Widget", u"API \u9875\u9762\u5360\u4f4d \u00b7 \u670d\u52a1\u542f\u52a8\u540e\u5728\u6b64\u663e\u793a\u5065\u5eb7\u5ea6", None))
        self.uiDetailDock.setWindowTitle(QCoreApplication.translate("Widget", u"\u4efb\u52a1\u8be6\u60c5", None))
        self.detailTabInfoButton.setText(QCoreApplication.translate("Widget", u"\u8be6\u60c5", None))
        self.detailTabEventsButton.setText(QCoreApplication.translate("Widget", u"\u4e8b\u4ef6", None))
        self.detailTabResultButton.setText(QCoreApplication.translate("Widget", u"\u7ed3\u679c", None))
        self.detailCloseButton.setText(QCoreApplication.translate("Widget", u"\u6536\u8d77", None))
        self.detailTaskCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u4efb\u52a1", None))
        self.detailTaskIdLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailStatusCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u72b6\u6001", None))
        self.detailStatusBadge.setText(QCoreApplication.translate("Widget", u"\u6392\u961f", None))
        self.detailTargetCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u76ee\u6807", None))
        self.detailTargetLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailProgressCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u8fdb\u5ea6", None))
        self.detailProgressLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailExitIpCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u51fa\u53e3 IP", None))
        self.detailExitIpLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailUserAgentCaptionLabel.setText(QCoreApplication.translate("Widget", u"UA", None))
        self.detailUserAgentLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailDwellCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u505c\u7559", None))
        self.detailDwellLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailStartCaptionLabel.setText(QCoreApplication.translate("Widget", u"\u5f00\u59cb", None))
        self.detailStartTimeLabel.setText(QCoreApplication.translate("Widget", u"\u2014", None))
        self.detailEventEmptyLabel.setText(QCoreApplication.translate("Widget", u"\u6682\u65e0\u4e8b\u4ef6 \u00b7 \u4efb\u52a1\u5f00\u59cb\u540e\u6309 seq \u8ffd\u52a0", None))
        self.detailResultEmptyLabel.setText(QCoreApplication.translate("Widget", u"\u6682\u65e0\u7ed3\u679c \u00b7 \u4efb\u52a1\u5b8c\u6210\u540e\u663e\u793a\u7801\u5b57\u94fe\u63a5\u4e0e\u51fa\u53e3 IP", None))
    # retranslateUi

