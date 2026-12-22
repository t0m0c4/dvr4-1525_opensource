#include "DvrAlarms.h"

#include <QAuthenticator>
#include <QCheckBox>
#include <QComboBox>
#include <QFormLayout>
#include <QGridLayout>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QInputDialog>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QMouseEvent>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QPainter>
#include <QProgressBar>
#include <QPushButton>
#include <QScrollArea>
#include <QSlider>
#include <QSpinBox>
#include <QStatusBar>
#include <QTabWidget>
#include <QTableWidget>
#include <QTimer>
#include <QUrl>
#include <QVBoxLayout>
#include <QXmlStreamReader>
#include <QXmlStreamWriter>

#include <algorithm>
#include <memory>

namespace {
constexpr const char *kDvrIp = "192.168.0.228";
constexpr int kHttpPort = 85;
constexpr const char *kUsername = "admin";
constexpr const char *kPassword = "12345";
constexpr int kCameras[] = {1, 2, 3, 4};

const QStringList kDayNames = {
    QStringLiteral("Mon"),
    QStringLiteral("Tue"),
    QStringLiteral("Wed"),
    QStringLiteral("Thu"),
    QStringLiteral("Fri"),
    QStringLiteral("Sat"),
    QStringLiteral("Sun"),
};

QUrl dvrUrl(const QString &path)
{
    QUrl url;
    url.setScheme(QStringLiteral("http"));
    url.setHost(QString::fromLatin1(kDvrIp));
    url.setPort(kHttpPort);
    url.setPath(path);
    return url;
}

QNetworkRequest makeRequest(const QString &path, bool isXml = false)
{
    QNetworkRequest req(dvrUrl(path));
    req.setAttribute(QNetworkRequest::CacheLoadControlAttribute, QNetworkRequest::AlwaysNetwork);
    req.setTransferTimeout(6000);
    if (isXml) {
        req.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("application/xml; charset=UTF-8"));
    }
    return req;
}

quint32 rowMaskForCols(int cols)
{
    if (cols >= 32) {
        return 0xFFFFFFFFu;
    }
    return (1u << cols) - 1u;
}

bool parseResponseStatus(const QByteArray &data, QString &statusCode, QString &statusString)
{
    QXmlStreamReader xml(data);
    bool found = false;
    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement()) {
            const auto name = xml.name();
            if (name == u"statusCode") {
                statusCode = xml.readElementText().trimmed();
                found = true;
            } else if (name == u"statusString") {
                statusString = xml.readElementText().trimmed();
                found = true;
            }
        }
    }
    return found;
}

MotionConfig parseMotionXml(const QByteArray &data, int fallbackChannel)
{
    MotionConfig cfg;
    cfg.channel = fallbackChannel;
    QMap<int, quint32> rows;

    QXmlStreamReader xml(data);
    int curRow = -1;
    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement()) {
            const auto name = xml.name();
            if (name == u"id") {
                cfg.channel = xml.readElementText().trimmed().toInt();
            } else if (name == u"enabled") {
                cfg.enabled = xml.readElementText().trimmed().compare(QStringLiteral("true"), Qt::CaseInsensitive) == 0;
            } else if (name == u"sensitivityLevel") {
                cfg.sensitivity = xml.readElementText().trimmed().toInt();
            } else if (name == u"rowGranularity") {
                cfg.rows = qMax(1, xml.readElementText().trimmed().toInt());
            } else if (name == u"columnGranularity") {
                cfg.cols = qBound(1, xml.readElementText().trimmed().toInt(), 32);
            } else if (name == u"rowNum") {
                curRow = xml.readElementText().trimmed().toInt();
            } else if (name == u"value" && curRow >= 1) {
                bool ok = false;
                const qint32 signedVal = xml.readElementText().trimmed().toInt(&ok);
                if (ok) {
                    rows[curRow] = static_cast<quint32>(signedVal);
                }
                curRow = -1;
            }
        }
    }

    cfg.rowMasks.fill(0, cfg.rows);
    for (int r = 1; r <= cfg.rows; ++r) {
        if (rows.contains(r)) {
            cfg.rowMasks[r - 1] = rows[r] & rowMaskForCols(cfg.cols);
        }
    }
    return cfg;
}

QByteArray serializeMotionXml(const MotionConfig &cfg)
{
    QByteArray out;
    QXmlStreamWriter w(&out);
    w.setAutoFormatting(true);
    w.writeStartDocument(QStringLiteral("1.0"));
    w.writeStartElement(QStringLiteral("MotionDetection"));
    w.writeAttribute(QStringLiteral("version"), QStringLiteral("1.0"));
    w.writeAttribute(QStringLiteral("xmlns"), QStringLiteral("urn:selfextension:psiaext-ver10-xsd"));
    w.writeTextElement(QStringLiteral("id"), QString::number(cfg.channel));
    w.writeTextElement(QStringLiteral("enabled"), cfg.enabled ? QStringLiteral("true") : QStringLiteral("false"));
    w.writeTextElement(QStringLiteral("sensitivityLevel"), QString::number(cfg.sensitivity));

    w.writeStartElement(QStringLiteral("granularity"));
    w.writeTextElement(QStringLiteral("rowGranularity"), QString::number(cfg.rows));
    w.writeTextElement(QStringLiteral("columnGranularity"), QString::number(cfg.cols));
    w.writeEndElement();

    const quint32 fullMask = rowMaskForCols(cfg.cols);
    w.writeStartElement(QStringLiteral("binsList"));
    for (int r = 0; r < cfg.rows; ++r) {
        const quint32 mask = (r < cfg.rowMasks.size() ? cfg.rowMasks[r] : 0u) & fullMask;
        // DVR represents a fully selected row as -1 (0xFFFFFFFF)
        const qint32 val = (mask == fullMask) ? -1 : static_cast<qint32>(mask);
        w.writeStartElement(QStringLiteral("bins"));
        w.writeTextElement(QStringLiteral("rowNum"), QString::number(r + 1));
        w.writeTextElement(QStringLiteral("value"), QString::number(val));
        w.writeEndElement();
    }
    w.writeEndElement();

    w.writeEndElement();
    w.writeEndDocument();
    return out;
}

TriggerConfig parseTriggerXml(const QByteArray &data)
{
    TriggerConfig cfg;
    QXmlStreamReader xml(data);
    bool inNotification = false;
    NotificationItem item;

    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement()) {
            const auto name = xml.name();
            if (!inNotification) {
                if (name == u"id") {
                    cfg.id = xml.readElementText().trimmed();
                } else if (name == u"eventType") {
                    cfg.eventType = xml.readElementText().trimmed();
                } else if (name == u"videoInputChannelID") {
                    cfg.videoInputChannelId = xml.readElementText().trimmed().toInt();
                } else if (name == u"EventTriggerNotification") {
                    inNotification = true;
                    item = NotificationItem();
                }
            } else {
                if (name == u"id") {
                    item.id = xml.readElementText().trimmed();
                } else if (name == u"notificationMethod") {
                    item.method = xml.readElementText().trimmed();
                } else if (name == u"videoInputID" || name == u"outputIOPortID") {
                    item.extraTag = name.toString();
                    item.extraValue = xml.readElementText().trimmed();
                }
            }
        } else if (xml.isEndElement() && xml.name() == u"EventTriggerNotification") {
            inNotification = false;
            if (!item.method.isEmpty()) {
                cfg.notifications.push_back(item);
            }
        }
    }
    return cfg;
}

QByteArray serializeTriggerXml(const TriggerConfig &cfg)
{
    QByteArray out;
    QXmlStreamWriter w(&out);
    w.setAutoFormatting(true);
    w.writeStartDocument(QStringLiteral("1.0"));
    w.writeStartElement(QStringLiteral("EventTrigger"));
    w.writeAttribute(QStringLiteral("xmlns:hik"), QStringLiteral("urn:selfextension:psiaext-ver10-xsd"));
    w.writeTextElement(QStringLiteral("id"), cfg.id);
    w.writeTextElement(QStringLiteral("eventType"), cfg.eventType);
    if (cfg.videoInputChannelId > 0) {
        w.writeTextElement(QStringLiteral("videoInputChannelID"), QString::number(cfg.videoInputChannelId));
    }

    w.writeStartElement(QStringLiteral("EventTriggerNotificationList"));
    for (const auto &n : cfg.notifications) {
        w.writeStartElement(QStringLiteral("EventTriggerNotification"));
        w.writeTextElement(QStringLiteral("id"), n.id);
        w.writeTextElement(QStringLiteral("notificationMethod"), n.method);
        if (!n.extraTag.isEmpty() && !n.extraValue.isEmpty()) {
            w.writeTextElement(n.extraTag, n.extraValue);
        }
        w.writeEndElement();
    }
    w.writeEndElement();

    w.writeEndElement();
    w.writeEndDocument();
    return out;
}

ScheduleConfig parseScheduleXml(const QByteArray &data)
{
    ScheduleConfig cfg;
    cfg.days.resize(7);
    for (int i = 0; i < 7; ++i) {
        cfg.days[i].dayOfWeek = i + 1;
    }

    QXmlStreamReader xml(data);
    bool inTimeList = false;
    bool inHolidayList = false;
    int curDay = 0;
    QString beginTime;
    QString endTime;

    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement()) {
            const auto name = xml.name();
            if (!inTimeList && !inHolidayList) {
                if (name == u"id") {
                    cfg.id = xml.readElementText().trimmed();
                } else if (name == u"eventType") {
                    cfg.eventType = xml.readElementText().trimmed();
                } else if (name == u"videoInputChannelID") {
                    cfg.videoInputChannelId = xml.readElementText().trimmed().toInt();
                } else if (name == u"TimeBlockList") {
                    inTimeList = true;
                } else if (name == u"HolidayBlockList") {
                    inHolidayList = true;
                }
            } else {
                if (name == u"TimeBlock") {
                    curDay = 0;
                    beginTime.clear();
                    endTime.clear();
                } else if (name == u"dayOfWeek") {
                    curDay = xml.readElementText().trimmed().toInt();
                } else if (name == u"beginTime") {
                    beginTime = xml.readElementText().trimmed();
                } else if (name == u"endTime") {
                    endTime = xml.readElementText().trimmed();
                }
            }
        } else if (xml.isEndElement()) {
            const auto name = xml.name();
            if (name == u"TimeBlockList") {
                inTimeList = false;
            } else if (name == u"HolidayBlockList") {
                inHolidayList = false;
            } else if (name == u"TimeBlock") {
                if (inTimeList && curDay >= 1 && curDay <= 7 && !beginTime.isEmpty() && !endTime.isEmpty()) {
                    // Use the first range per day for compact editing
                    auto &day = cfg.days[curDay - 1];
                    if (!day.enabled) {
                        day.enabled = true;
                        day.beginTime = beginTime;
                        day.endTime = endTime;
                    }
                } else if (inHolidayList && !beginTime.isEmpty() && !endTime.isEmpty()) {
                    cfg.holidayRanges.push_back({beginTime, endTime});
                }
            }
        }
    }
    return cfg;
}

QByteArray serializeScheduleXml(const ScheduleConfig &cfg)
{
    QByteArray out;
    QXmlStreamWriter w(&out);
    w.setAutoFormatting(true);
    w.writeStartDocument(QStringLiteral("1.0"));
    w.writeStartElement(QStringLiteral("EventSchedule"));
    w.writeAttribute(QStringLiteral("xmlns:hik"), QStringLiteral("urn:selfextension:psiaext-ver10-xsd"));
    w.writeTextElement(QStringLiteral("id"), cfg.id);
    w.writeTextElement(QStringLiteral("eventType"), cfg.eventType);
    if (cfg.videoInputChannelId > 0) {
        w.writeTextElement(QStringLiteral("videoInputChannelID"), QString::number(cfg.videoInputChannelId));
    }

    w.writeStartElement(QStringLiteral("TimeBlockList"));
    for (const auto &d : cfg.days) {
        if (!d.enabled) {
            continue;
        }
        w.writeStartElement(QStringLiteral("TimeBlock"));
        w.writeTextElement(QStringLiteral("dayOfWeek"), QString::number(d.dayOfWeek));
        w.writeStartElement(QStringLiteral("TimeRange"));
        w.writeTextElement(QStringLiteral("beginTime"), d.beginTime);
        w.writeTextElement(QStringLiteral("endTime"), d.endTime);
        w.writeEndElement();
        w.writeEndElement();
    }
    w.writeEndElement();

    w.writeStartElement(QStringLiteral("HolidayBlockList"));
    for (const auto &h : cfg.holidayRanges) {
        w.writeStartElement(QStringLiteral("TimeBlock"));
        w.writeStartElement(QStringLiteral("TimeRange"));
        w.writeTextElement(QStringLiteral("beginTime"), h.first);
        w.writeTextElement(QStringLiteral("endTime"), h.second);
        w.writeEndElement();
        w.writeEndElement();
    }
    w.writeEndElement();

    w.writeEndElement();
    w.writeEndDocument();
    return out;
}

bool isStandardToggleMethod(const QString &method)
{
    return method == QStringLiteral("beep")
           || method == QStringLiteral("monitorAlarm")
           || method == QStringLiteral("email")
           || method == QStringLiteral("FTP")
           || method == QStringLiteral("center")
           || method == QStringLiteral("record");
}

QVector<HddInfo> parseHddListXml(const QByteArray &data)
{
    QVector<HddInfo> list;
    QXmlStreamReader xml(data);
    bool inHdd = false;
    HddInfo hdd;

    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement()) {
            const auto name = xml.name();
            if (name == u"hdd") {
                inHdd = true;
                hdd = HddInfo();
            } else if (inHdd) {
                if (name == u"id") {
                    hdd.id = xml.readElementText().trimmed().toInt();
                } else if (name == u"hddName") {
                    hdd.name = xml.readElementText().trimmed();
                } else if (name == u"hddType") {
                    hdd.type = xml.readElementText().trimmed();
                } else if (name == u"status") {
                    hdd.status = xml.readElementText().trimmed();
                } else if (name == u"property") {
                    hdd.property = xml.readElementText().trimmed();
                } else if (name == u"capacity") {
                    hdd.capacityMb = xml.readElementText().trimmed().toLongLong();
                } else if (name == u"freeSpace") {
                    hdd.freeMb = xml.readElementText().trimmed().toLongLong();
                }
            }
        } else if (xml.isEndElement() && xml.name() == u"hdd") {
            inHdd = false;
            if (hdd.id > 0) {
                list.push_back(hdd);
            }
        }
    }
    return list;
}

bool parseFormatStatusXml(const QByteArray &data, bool &formatting, int &percent)
{
    formatting = false;
    percent = 0;
    bool found = false;
    QXmlStreamReader xml(data);
    while (!xml.atEnd()) {
        xml.readNext();
        if (xml.isStartElement()) {
            const auto name = xml.name();
            // DVR firmware spells this <formating> (one 't')
            if (name == u"formating" || name == u"formatting") {
                formatting = xml.readElementText().trimmed().compare(QStringLiteral("true"), Qt::CaseInsensitive) == 0;
                found = true;
            } else if (name == u"percent") {
                percent = qBound(0, xml.readElementText().trimmed().toInt(), 100);
                found = true;
            }
        }
    }
    return found;
}

QString formatMb(qint64 mb)
{
    if (mb >= 1024) {
        return QStringLiteral("%1 GB (%2 MB)").arg(mb / 1024.0, 0, 'f', 1).arg(mb);
    }
    return QStringLiteral("%1 MB").arg(mb);
}
} // namespace

bool TriggerConfig::hasMethod(const QString &method) const
{
    for (const auto &n : notifications) {
        if (n.method.compare(method, Qt::CaseInsensitive) == 0) {
            return true;
        }
    }
    return false;
}

bool TriggerConfig::hasRecordChannel(int ch) const
{
    const QString target = QString::number(ch);
    for (const auto &n : notifications) {
        if (n.method == QStringLiteral("record") && n.extraValue == target) {
            return true;
        }
    }
    return false;
}

MotionGridWidget::MotionGridWidget(QWidget *parent)
    : QWidget(parent)
{
    setMinimumSize(440, 300);
    setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Expanding);
    m_masks.fill(0, m_rows);
}

void MotionGridWidget::setGridSize(int rows, int cols)
{
    m_rows = qMax(1, rows);
    m_cols = qBound(1, cols, 32);
    m_masks.fill(0, m_rows);
    update();
}

void MotionGridWidget::setRowMasks(const QVector<quint32> &masks)
{
    m_masks = masks;
    m_masks.resize(m_rows);
    update();
}

QVector<quint32> MotionGridWidget::rowMasks() const
{
    return m_masks;
}

void MotionGridWidget::setBackgroundImage(const QPixmap &pixmap)
{
    m_background = pixmap;
    update();
}

void MotionGridWidget::setAllCells(bool enabled)
{
    const quint32 val = enabled ? rowMaskForCols(m_cols) : 0u;
    m_masks.fill(val, m_rows);
    update();
}

QRect MotionGridWidget::gridRect() const
{
    // Preserve 4:3-ish camera aspect ratio centered in widget
    const QRect outer = rect().adjusted(2, 2, -2, -2);
    if (m_background.isNull()) {
        return outer;
    }
    const QSize fitted = m_background.size().scaled(outer.size(), Qt::KeepAspectRatio);
    const int x = outer.x() + (outer.width() - fitted.width()) / 2;
    const int y = outer.y() + (outer.height() - fitted.height()) / 2;
    return QRect(QPoint(x, y), fitted);
}

bool MotionGridWidget::cellAt(const QPoint &pos, int &row, int &col) const
{
    const QRect gr = gridRect();
    if (!gr.contains(pos) || gr.width() <= 0 || gr.height() <= 0) {
        return false;
    }
    col = qBound(0, (pos.x() - gr.x()) * m_cols / gr.width(), m_cols - 1);
    row = qBound(0, (pos.y() - gr.y()) * m_rows / gr.height(), m_rows - 1);
    return true;
}

void MotionGridWidget::setCell(int row, int col, bool enabled)
{
    if (row < 0 || row >= m_rows || col < 0 || col >= m_cols) {
        return;
    }
    const quint32 bit = 1u << col;
    if (enabled) {
        m_masks[row] |= bit;
    } else {
        m_masks[row] &= ~bit;
    }
    update();
}

void MotionGridWidget::paintEvent(QPaintEvent *event)
{
    Q_UNUSED(event);
    QPainter p(this);
    p.fillRect(rect(), QColor(20, 20, 20));

    const QRect gr = gridRect();
    if (!m_background.isNull()) {
        p.drawPixmap(gr, m_background);
    } else {
        p.fillRect(gr, QColor(36, 36, 36));
    }

    const qreal cw = static_cast<qreal>(gr.width()) / m_cols;
    const qreal ch = static_cast<qreal>(gr.height()) / m_rows;

    const QBrush activeBrush(QColor(220, 50, 50, 95));
    const QPen linePen(QColor(255, 255, 255, 70), 1);

    for (int r = 0; r < m_rows; ++r) {
        const quint32 mask = r < m_masks.size() ? m_masks[r] : 0u;
        for (int c = 0; c < m_cols; ++c) {
            const QRectF cell(gr.x() + c * cw, gr.y() + r * ch, cw, ch);
            if ((mask & (1u << c)) != 0) {
                p.fillRect(cell, activeBrush);
            }
            p.setPen(linePen);
            p.drawRect(cell);
        }
    }
}

void MotionGridWidget::mousePressEvent(QMouseEvent *event)
{
    if (event->button() != Qt::LeftButton) {
        QWidget::mousePressEvent(event);
        return;
    }
    int r = 0, c = 0;
    if (cellAt(event->pos(), r, c)) {
        const bool isActive = (m_masks[r] & (1u << c)) != 0;
        m_paintValue = !isActive;
        m_dragging = true;
        setCell(r, c, m_paintValue);
    }
}

void MotionGridWidget::mouseMoveEvent(QMouseEvent *event)
{
    if (!m_dragging) {
        QWidget::mouseMoveEvent(event);
        return;
    }
    int r = 0, c = 0;
    if (cellAt(event->pos(), r, c)) {
        setCell(r, c, m_paintValue);
    }
}

void MotionGridWidget::mouseReleaseEvent(QMouseEvent *event)
{
    if (event->button() == Qt::LeftButton) {
        m_dragging = false;
    }
    QWidget::mouseReleaseEvent(event);
}

MainWindow::MainWindow(QWidget *parent)
    : QMainWindow(parent)
    , m_nam(new QNetworkAccessManager(this))
{
    setWindowTitle(QStringLiteral("Swann DVR Motion & Alarms (%1)").arg(QString::fromLatin1(kDvrIp)));
    resize(1100, 740);

    connect(m_nam, &QNetworkAccessManager::authenticationRequired,
            this, &MainWindow::onAuthRequired);

    m_systemAlarmIds = {
        QStringLiteral("diskfull"),
        QStringLiteral("diskerror"),
        QStringLiteral("nicbroken"),
        QStringLiteral("ipconflict"),
        QStringLiteral("illaccess"),
        QStringLiteral("badvideo"),
        QStringLiteral("recordingfailure"),
        QStringLiteral("videomismatch"),
    };
    m_systemAlarmLabels = {
        QStringLiteral("HDD Full"),
        QStringLiteral("HDD Error"),
        QStringLiteral("Network Disconnected"),
        QStringLiteral("IP Conflict"),
        QStringLiteral("Illegal Login"),
        QStringLiteral("Video Exception"),
        QStringLiteral("Recording Failure"),
        QStringLiteral("Video Mismatch"),
    };

    auto *tabs = new QTabWidget(this);
    buildMotionTab(tabs);
    buildSystemAlarmsTab(tabs);
    buildStorageTab(tabs);
    setCentralWidget(tabs);

    m_formatTimer = new QTimer(this);
    m_formatTimer->setInterval(1000);
    connect(m_formatTimer, &QTimer::timeout, this, &MainWindow::pollFormatStatus);

    m_statusLabel = new QLabel(QStringLiteral("Ready"), this);
    statusBar()->addWidget(m_statusLabel, 1);

    loadAllForCurrentChannel();
    loadSystemAlarms();
    loadStorage();
}

void MainWindow::buildMotionTab(QTabWidget *tabs)
{
    auto *page = new QWidget(tabs);
    auto *root = new QVBoxLayout(page);
    root->setSpacing(8);

    // Top bar
    auto *top = new QHBoxLayout();
    top->addWidget(new QLabel(QStringLiteral("Camera:"), page));

    m_channelBox = new QComboBox(page);
    for (int cam : kCameras) {
        m_channelBox->addItem(QStringLiteral("Camera %1").arg(cam), cam);
    }
    connect(m_channelBox, &QComboBox::currentIndexChanged, this, &MainWindow::onChannelChanged);
    top->addWidget(m_channelBox);

    auto *reloadBtn = new QPushButton(QStringLiteral("Reload"), page);
    connect(reloadBtn, &QPushButton::clicked, this, &MainWindow::loadAllForCurrentChannel);
    top->addWidget(reloadBtn);

    auto *snapBtn = new QPushButton(QStringLiteral("Refresh Snapshot"), page);
    connect(snapBtn, &QPushButton::clicked, this, &MainWindow::loadSnapshot);
    top->addWidget(snapBtn);

    top->addStretch(1);

    auto *saveBtn = new QPushButton(QStringLiteral("Apply Changes"), page);
    saveBtn->setStyleSheet(QStringLiteral("QPushButton { background: #2d6cdf; color: white; font-weight: bold; padding: 6px 14px; }"));
    connect(saveBtn, &QPushButton::clicked, this, &MainWindow::saveMotionAndTrigger);
    top->addWidget(saveBtn);

    root->addLayout(top);

    // Main split: left = motion grid, right = controls
    auto *body = new QHBoxLayout();

    // Left: grid + tools
    auto *leftBox = new QGroupBox(QStringLiteral("Motion Zone Grid (click or drag to toggle cells)"), page);
    auto *leftLayout = new QVBoxLayout(leftBox);
    m_grid = new MotionGridWidget(leftBox);
    leftLayout->addWidget(m_grid, 1);

    auto *gridTools = new QHBoxLayout();
    auto *selectAllBtn = new QPushButton(QStringLiteral("Select All"), leftBox);
    connect(selectAllBtn, &QPushButton::clicked, this, [this]() { m_grid->setAllCells(true); });
    auto *clearAllBtn = new QPushButton(QStringLiteral("Clear All"), leftBox);
    connect(clearAllBtn, &QPushButton::clicked, this, [this]() { m_grid->setAllCells(false); });
    gridTools->addWidget(selectAllBtn);
    gridTools->addWidget(clearAllBtn);
    gridTools->addStretch(1);
    leftLayout->addLayout(gridTools);

    body->addWidget(leftBox, 3);

    // Right: scrollable controls
    auto *rightScroll = new QScrollArea(page);
    rightScroll->setWidgetResizable(true);
    rightScroll->setMinimumWidth(360);
    auto *rightPanel = new QWidget(rightScroll);
    auto *rightLayout = new QVBoxLayout(rightPanel);

    // Detection settings
    auto *detectGroup = new QGroupBox(QStringLiteral("Motion Detection"), rightPanel);
    auto *detectForm = new QFormLayout(detectGroup);
    m_motionEnabled = new QCheckBox(QStringLiteral("Enable motion detection"), detectGroup);
    detectForm->addRow(m_motionEnabled);

    auto *sensRow = new QHBoxLayout();
    m_sensitivitySlider = new QSlider(Qt::Horizontal, detectGroup);
    m_sensitivitySlider->setRange(0, 100);
    m_sensitivitySpin = new QSpinBox(detectGroup);
    m_sensitivitySpin->setRange(0, 100);
    connect(m_sensitivitySlider, &QSlider::valueChanged, m_sensitivitySpin, &QSpinBox::setValue);
    connect(m_sensitivitySpin, &QSpinBox::valueChanged, m_sensitivitySlider, &QSlider::setValue);
    sensRow->addWidget(m_sensitivitySlider, 1);
    sensRow->addWidget(m_sensitivitySpin);
    detectForm->addRow(QStringLiteral("Sensitivity:"), sensRow);
    rightLayout->addWidget(detectGroup);

    // Alarm actions (VMD trigger notifications)
    auto *actionGroup = new QGroupBox(QStringLiteral("Motion Alarm Actions"), rightPanel);
    auto *actionLayout = new QVBoxLayout(actionGroup);

    auto *methodsGrid = new QGridLayout();
    m_vmdBeep = new QCheckBox(QStringLiteral("Audible Beep (DVR Buzzer)"), actionGroup);
    m_vmdMonitor = new QCheckBox(QStringLiteral("Full-Screen Monitor Alarm"), actionGroup);
    m_vmdEmail = new QCheckBox(QStringLiteral("Send Email"), actionGroup);
    m_vmdFtp = new QCheckBox(QStringLiteral("Upload to FTP"), actionGroup);
    m_vmdCenter = new QCheckBox(QStringLiteral("Notify Center"), actionGroup);

    methodsGrid->addWidget(m_vmdBeep, 0, 0);
    methodsGrid->addWidget(m_vmdMonitor, 0, 1);
    methodsGrid->addWidget(m_vmdEmail, 1, 0);
    methodsGrid->addWidget(m_vmdFtp, 1, 1);
    methodsGrid->addWidget(m_vmdCenter, 2, 0);
    actionLayout->addLayout(methodsGrid);

    auto *recLabel = new QLabel(QStringLiteral("Trigger recording on:"), actionGroup);
    actionLayout->addWidget(recLabel);
    auto *recRow = new QHBoxLayout();
    for (int cam : kCameras) {
        auto *cb = new QCheckBox(QStringLiteral("Cam %1").arg(cam), actionGroup);
        m_vmdRecordBoxes.push_back(cb);
        recRow->addWidget(cb);
    }
    recRow->addStretch(1);
    actionLayout->addLayout(recRow);
    rightLayout->addWidget(actionGroup);

    // Arming schedule
    auto *schedGroup = new QGroupBox(QStringLiteral("Arming Schedule (HH:MM:SS, 24:00:00 = end of day)"), rightPanel);
    auto *schedLayout = new QVBoxLayout(schedGroup);
    auto *schedGrid = new QGridLayout();
    schedGrid->addWidget(new QLabel(QStringLiteral("Day"), schedGroup), 0, 0);
    schedGrid->addWidget(new QLabel(QStringLiteral("Start"), schedGroup), 0, 1);
    schedGrid->addWidget(new QLabel(QStringLiteral("End"), schedGroup), 0, 2);

    for (int i = 0; i < 7; ++i) {
        auto *dayCb = new QCheckBox(kDayNames[i], schedGroup);
        auto *startEdit = new QLineEdit(QStringLiteral("00:00:00"), schedGroup);
        auto *endEdit = new QLineEdit(QStringLiteral("24:00:00"), schedGroup);
        startEdit->setMaximumWidth(80);
        endEdit->setMaximumWidth(80);
        connect(dayCb, &QCheckBox::toggled, startEdit, &QLineEdit::setEnabled);
        connect(dayCb, &QCheckBox::toggled, endEdit, &QLineEdit::setEnabled);

        m_dayEnabled.push_back(dayCb);
        m_dayStart.push_back(startEdit);
        m_dayEnd.push_back(endEdit);

        schedGrid->addWidget(dayCb, i + 1, 0);
        schedGrid->addWidget(startEdit, i + 1, 1);
        schedGrid->addWidget(endEdit, i + 1, 2);
    }
    schedLayout->addLayout(schedGrid);

    auto *schedBtns = new QHBoxLayout();
    auto *allDayBtn = new QPushButton(QStringLiteral("All 24/7"), schedGroup);
    connect(allDayBtn, &QPushButton::clicked, this, [this]() {
        for (int i = 0; i < 7; ++i) {
            m_dayEnabled[i]->setChecked(true);
            m_dayStart[i]->setText(QStringLiteral("00:00:00"));
            m_dayEnd[i]->setText(QStringLiteral("24:00:00"));
        }
    });
    auto *copyMonBtn = new QPushButton(QStringLiteral("Copy Mon -> All"), schedGroup);
    connect(copyMonBtn, &QPushButton::clicked, this, [this]() {
        const bool en = m_dayEnabled[0]->isChecked();
        const QString s = m_dayStart[0]->text();
        const QString e = m_dayEnd[0]->text();
        for (int i = 1; i < 7; ++i) {
            m_dayEnabled[i]->setChecked(en);
            m_dayStart[i]->setText(s);
            m_dayEnd[i]->setText(e);
        }
    });
    schedBtns->addWidget(allDayBtn);
    schedBtns->addWidget(copyMonBtn);
    schedBtns->addStretch(1);
    schedLayout->addLayout(schedBtns);
    rightLayout->addWidget(schedGroup);

    rightLayout->addStretch(1);
    rightScroll->setWidget(rightPanel);
    body->addWidget(rightScroll, 2);

    root->addLayout(body, 1);
    tabs->addTab(page, QStringLiteral("Motion Detection"));
}

void MainWindow::buildSystemAlarmsTab(QTabWidget *tabs)
{
    auto *page = new QWidget(tabs);
    auto *root = new QVBoxLayout(page);
    root->setSpacing(8);

    auto *top = new QHBoxLayout();
    top->addWidget(new QLabel(QStringLiteral("Configure actions for DVR system exception alarms:"), page));
    top->addStretch(1);

    auto *reloadBtn = new QPushButton(QStringLiteral("Reload"), page);
    connect(reloadBtn, &QPushButton::clicked, this, &MainWindow::loadSystemAlarms);
    top->addWidget(reloadBtn);

    auto *saveBtn = new QPushButton(QStringLiteral("Apply System Alarms"), page);
    saveBtn->setStyleSheet(QStringLiteral("QPushButton { background: #2d6cdf; color: white; font-weight: bold; padding: 6px 14px; }"));
    connect(saveBtn, &QPushButton::clicked, this, &MainWindow::saveSystemAlarms);
    top->addWidget(saveBtn);
    root->addLayout(top);

    m_alarmTable = new QTableWidget(m_systemAlarmIds.size(), 6, page);
    m_alarmTable->setHorizontalHeaderLabels({
        QStringLiteral("Alarm Event"),
        QStringLiteral("Audible Beep"),
        QStringLiteral("Monitor Alarm"),
        QStringLiteral("Email"),
        QStringLiteral("Notify Center"),
        QStringLiteral("FTP"),
    });
    m_alarmTable->verticalHeader()->setVisible(false);
    m_alarmTable->setEditTriggers(QAbstractItemView::NoEditTriggers);
    m_alarmTable->setSelectionMode(QAbstractItemView::NoSelection);
    m_alarmTable->horizontalHeader()->setSectionResizeMode(0, QHeaderView::Stretch);
    for (int c = 1; c < 6; ++c) {
        m_alarmTable->horizontalHeader()->setSectionResizeMode(c, QHeaderView::ResizeToContents);
    }

    for (int r = 0; r < m_systemAlarmIds.size(); ++r) {
        auto *labelItem = new QTableWidgetItem(
            QStringLiteral("%1 (%2)").arg(m_systemAlarmLabels[r], m_systemAlarmIds[r]));
        m_alarmTable->setItem(r, 0, labelItem);

        for (int c = 1; c < 6; ++c) {
            auto *checkItem = new QTableWidgetItem();
            checkItem->setFlags(Qt::ItemIsUserCheckable | Qt::ItemIsEnabled);
            checkItem->setCheckState(Qt::Unchecked);
            m_alarmTable->setItem(r, c, checkItem);
        }
    }

    root->addWidget(m_alarmTable, 1);
    tabs->addTab(page, QStringLiteral("System Alarms"));
}

void MainWindow::buildStorageTab(QTabWidget *tabs)
{
    auto *page = new QWidget(tabs);
    auto *root = new QVBoxLayout(page);
    root->setSpacing(8);

    auto *top = new QHBoxLayout();
    top->addWidget(new QLabel(QStringLiteral("DVR Hard Disk Status:"), page));
    top->addStretch(1);

    auto *refreshBtn = new QPushButton(QStringLiteral("Refresh"), page);
    connect(refreshBtn, &QPushButton::clicked, this, &MainWindow::loadStorage);
    top->addWidget(refreshBtn);

    m_formatBtn = new QPushButton(QStringLiteral("Format Selected Disk..."), page);
    m_formatBtn->setStyleSheet(QStringLiteral("QPushButton { background: #b83227; color: white; font-weight: bold; padding: 6px 14px; }"));
    connect(m_formatBtn, &QPushButton::clicked, this, &MainWindow::formatSelectedDisk);
    top->addWidget(m_formatBtn);
    root->addLayout(top);

    m_hddTable = new QTableWidget(0, 8, page);
    m_hddTable->setHorizontalHeaderLabels({
        QStringLiteral("ID"),
        QStringLiteral("Name"),
        QStringLiteral("Type"),
        QStringLiteral("Status"),
        QStringLiteral("Access"),
        QStringLiteral("Capacity"),
        QStringLiteral("Free"),
        QStringLiteral("Fullness"),
    });
    m_hddTable->verticalHeader()->setVisible(false);
    m_hddTable->setEditTriggers(QAbstractItemView::NoEditTriggers);
    m_hddTable->setSelectionBehavior(QAbstractItemView::SelectRows);
    m_hddTable->setSelectionMode(QAbstractItemView::SingleSelection);
    for (int c = 0; c < 7; ++c) {
        m_hddTable->horizontalHeader()->setSectionResizeMode(c, QHeaderView::ResizeToContents);
    }
    m_hddTable->horizontalHeader()->setSectionResizeMode(7, QHeaderView::Stretch);
    root->addWidget(m_hddTable, 1);

    auto *note = new QLabel(
        QStringLiteral("Note: 100% full (0 MB free) is normal when loop recording is enabled — "
                       "the DVR pre-allocates the drive and automatically overwrites the oldest footage."),
        page);
    note->setWordWrap(true);
    note->setStyleSheet(QStringLiteral("color: #666; font-size: 11px;"));
    root->addWidget(note);

    auto *progRow = new QHBoxLayout();
    m_formatLabel = new QLabel(QString(), page);
    m_formatProgress = new QProgressBar(page);
    m_formatProgress->setRange(0, 100);
    m_formatProgress->setValue(0);
    m_formatProgress->setVisible(false);
    m_formatLabel->setVisible(false);
    progRow->addWidget(m_formatLabel);
    progRow->addWidget(m_formatProgress, 1);
    root->addLayout(progRow);

    tabs->addTab(page, QStringLiteral("Storage / Disk"));
}

int MainWindow::currentChannel() const
{
    return m_channelBox->currentData().toInt();
}

void MainWindow::setStatus(const QString &text, bool isError)
{
    m_statusLabel->setText(text);
    m_statusLabel->setStyleSheet(isError ? QStringLiteral("color: #c0392b; font-weight: bold;")
                                         : QStringLiteral(""));
}

void MainWindow::onAuthRequired(QNetworkReply *reply, QAuthenticator *authenticator)
{
    Q_UNUSED(reply);
    authenticator->setUser(QString::fromLatin1(kUsername));
    authenticator->setPassword(QString::fromLatin1(kPassword));
}

void MainWindow::onChannelChanged()
{
    loadAllForCurrentChannel();
}

void MainWindow::loadAllForCurrentChannel()
{
    const int ch = currentChannel();
    setStatus(QStringLiteral("Loading Camera %1 settings...").arg(ch));
    fetchMotion(ch);
    fetchTrigger(ch);
    fetchSchedule(ch);
    loadSnapshot();
}

void MainWindow::loadSnapshot()
{
    const int ch = currentChannel();
    const QString path = QStringLiteral("/PSIA/Streaming/channels/%101/picture").arg(ch);
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply, ch]() {
        reply->deleteLater();
        if (ch != currentChannel()) {
            return;
        }
        if (reply->error() != QNetworkReply::NoError) {
            m_grid->setBackgroundImage(QPixmap());
            return;
        }
        QPixmap pix;
        if (pix.loadFromData(reply->readAll(), "JPEG")) {
            m_grid->setBackgroundImage(pix);
        }
    });
}

void MainWindow::fetchMotion(int ch)
{
    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/MotionDetection/%1").arg(ch);
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply, ch]() {
        reply->deleteLater();
        if (ch != currentChannel()) {
            return;
        }
        if (reply->error() != QNetworkReply::NoError) {
            setStatus(QStringLiteral("Failed to load motion config: %1").arg(reply->errorString()), true);
            return;
        }
        m_currentMotion = parseMotionXml(reply->readAll(), ch);
        populateMotionUi(m_currentMotion);
        setStatus(QStringLiteral("Loaded Camera %1 settings").arg(ch));
    });
}

void MainWindow::fetchTrigger(int ch)
{
    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/Event/triggers/VMD-%1").arg(ch);
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply, ch]() {
        reply->deleteLater();
        if (ch != currentChannel()) {
            return;
        }
        if (reply->error() != QNetworkReply::NoError) {
            setStatus(QStringLiteral("Failed to load VMD-%1 trigger: %2").arg(ch).arg(reply->errorString()), true);
            return;
        }
        m_currentVmdTrigger = parseTriggerXml(reply->readAll());
        populateTriggerUi(m_currentVmdTrigger);
    });
}

void MainWindow::fetchSchedule(int ch)
{
    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/Event/schedules/VMD_video%1").arg(ch);
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply, ch]() {
        reply->deleteLater();
        if (ch != currentChannel()) {
            return;
        }
        if (reply->error() != QNetworkReply::NoError) {
            setStatus(QStringLiteral("Failed to load VMD schedule: %1").arg(reply->errorString()), true);
            return;
        }
        m_currentSchedule = parseScheduleXml(reply->readAll());
        populateScheduleUi(m_currentSchedule);
    });
}

void MainWindow::populateMotionUi(const MotionConfig &cfg)
{
    m_motionEnabled->setChecked(cfg.enabled);
    m_sensitivitySpin->setValue(cfg.sensitivity);
    m_grid->setGridSize(cfg.rows, cfg.cols);
    m_grid->setRowMasks(cfg.rowMasks);
}

void MainWindow::populateTriggerUi(const TriggerConfig &cfg)
{
    m_vmdBeep->setChecked(cfg.hasMethod(QStringLiteral("beep")));
    m_vmdMonitor->setChecked(cfg.hasMethod(QStringLiteral("monitorAlarm")));
    m_vmdEmail->setChecked(cfg.hasMethod(QStringLiteral("email")));
    m_vmdFtp->setChecked(cfg.hasMethod(QStringLiteral("FTP")));
    m_vmdCenter->setChecked(cfg.hasMethod(QStringLiteral("center")));

    for (int i = 0; i < m_vmdRecordBoxes.size(); ++i) {
        m_vmdRecordBoxes[i]->setChecked(cfg.hasRecordChannel(kCameras[i]));
    }
}

void MainWindow::populateScheduleUi(const ScheduleConfig &cfg)
{
    for (int i = 0; i < 7 && i < cfg.days.size(); ++i) {
        const auto &d = cfg.days[i];
        m_dayEnabled[i]->setChecked(d.enabled);
        m_dayStart[i]->setText(d.beginTime);
        m_dayEnd[i]->setText(d.endTime);
        m_dayStart[i]->setEnabled(d.enabled);
        m_dayEnd[i]->setEnabled(d.enabled);
    }
}

void MainWindow::saveMotionAndTrigger()
{
    const int ch = currentChannel();

    // 1. Build MotionDetection XML
    MotionConfig motion = m_currentMotion;
    motion.channel = ch;
    motion.enabled = m_motionEnabled->isChecked();
    motion.sensitivity = m_sensitivitySpin->value();
    motion.rowMasks = m_grid->rowMasks();

    // 2. Build VMD Trigger XML (preserving any unrecognized/IO notifications)
    TriggerConfig trigger;
    trigger.id = QStringLiteral("VMD-%1").arg(ch);
    trigger.eventType = QStringLiteral("VMD");
    trigger.videoInputChannelId = ch;

    for (const auto &n : m_currentVmdTrigger.notifications) {
        if (!isStandardToggleMethod(n.method)) {
            trigger.notifications.push_back(n);
        }
    }
    auto addSimple = [&](const QString &id, const QString &method, bool on) {
        if (on) {
            trigger.notifications.push_back({id, method, QString(), QString()});
        }
    };
    addSimple(QStringLiteral("beep"), QStringLiteral("beep"), m_vmdBeep->isChecked());
    addSimple(QStringLiteral("monitorAlarm"), QStringLiteral("monitorAlarm"), m_vmdMonitor->isChecked());
    addSimple(QStringLiteral("email"), QStringLiteral("email"), m_vmdEmail->isChecked());
    addSimple(QStringLiteral("FTP"), QStringLiteral("FTP"), m_vmdFtp->isChecked());
    addSimple(QStringLiteral("center"), QStringLiteral("center"), m_vmdCenter->isChecked());

    for (int i = 0; i < m_vmdRecordBoxes.size(); ++i) {
        if (m_vmdRecordBoxes[i]->isChecked()) {
            const QString camStr = QString::number(kCameras[i]);
            trigger.notifications.push_back({
                QStringLiteral("record-%1").arg(camStr),
                QStringLiteral("record"),
                QStringLiteral("videoInputID"),
                camStr,
            });
        }
    }

    // 3. Build Schedule XML (preserving holiday blocks)
    ScheduleConfig sched = m_currentSchedule;
    sched.id = QStringLiteral("VMD_video%1").arg(ch);
    sched.eventType = QStringLiteral("VMD");
    sched.videoInputChannelId = ch;
    sched.days.resize(7);
    for (int i = 0; i < 7; ++i) {
        sched.days[i].dayOfWeek = i + 1;
        sched.days[i].enabled = m_dayEnabled[i]->isChecked();
        sched.days[i].beginTime = m_dayStart[i]->text().trimmed();
        sched.days[i].endTime = m_dayEnd[i]->text().trimmed();
    }

    setStatus(QStringLiteral("Saving Camera %1 settings...").arg(ch));

    // Send sequentially so the older DVR web server handles each PUT cleanly
    const QString motionPath = QStringLiteral("/PSIA/Custom/SelfExt/MotionDetection/%1").arg(ch);
    const QString triggerPath = QStringLiteral("/PSIA/Custom/SelfExt/Event/triggers/VMD-%1").arg(ch);
    const QString schedPath = QStringLiteral("/PSIA/Custom/SelfExt/Event/schedules/VMD_video%1").arg(ch);

    sendPutXml(motionPath, serializeMotionXml(motion), QStringLiteral("MotionDetection"),
               [this, ch, motion, trigger, sched, triggerPath, schedPath](bool ok1) {
                   if (!ok1) {
                       return;
                   }
                   m_currentMotion = motion;
                   sendPutXml(triggerPath, serializeTriggerXml(trigger), QStringLiteral("VMD trigger"),
                              [this, ch, trigger, sched, schedPath](bool ok2) {
                                  if (!ok2) {
                                      return;
                                  }
                                  m_currentVmdTrigger = trigger;
                                  sendPutXml(schedPath, serializeScheduleXml(sched), QStringLiteral("VMD schedule"),
                                             [this, ch, sched](bool ok3) {
                                                 if (ok3) {
                                                     m_currentSchedule = sched;
                                                     setStatus(QStringLiteral("Saved Camera %1 motion, alarms, and schedule.").arg(ch));
                                                 }
                                             });
                              });
               });
}

void MainWindow::loadSystemAlarms()
{
    for (const QString &id : m_systemAlarmIds) {
        fetchSystemTrigger(id);
    }
}

void MainWindow::fetchSystemTrigger(const QString &triggerId)
{
    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/Event/triggers/%1").arg(triggerId);
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply, triggerId]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            return;
        }
        TriggerConfig cfg = parseTriggerXml(reply->readAll());
        if (cfg.id.isEmpty()) {
            cfg.id = triggerId;
            cfg.eventType = triggerId;
        }
        m_systemTriggers[triggerId] = cfg;
        populateSystemAlarmRow(cfg);
    });
}

void MainWindow::populateSystemAlarmRow(const TriggerConfig &cfg)
{
    const int row = m_systemAlarmIds.indexOf(cfg.id);
    if (row < 0) {
        return;
    }
    const QStringList methods = {
        QStringLiteral("beep"),
        QStringLiteral("monitorAlarm"),
        QStringLiteral("email"),
        QStringLiteral("center"),
        QStringLiteral("FTP"),
    };
    for (int i = 0; i < methods.size(); ++i) {
        if (auto *item = m_alarmTable->item(row, i + 1)) {
            item->setCheckState(cfg.hasMethod(methods[i]) ? Qt::Checked : Qt::Unchecked);
        }
    }
}

void MainWindow::saveSystemAlarms()
{
    const QStringList methods = {
        QStringLiteral("beep"),
        QStringLiteral("monitorAlarm"),
        QStringLiteral("email"),
        QStringLiteral("center"),
        QStringLiteral("FTP"),
    };

    QVector<TriggerConfig> queue;
    for (int row = 0; row < m_systemAlarmIds.size(); ++row) {
        const QString id = m_systemAlarmIds[row];
        TriggerConfig cfg = m_systemTriggers.value(id);
        cfg.id = id;
        if (cfg.eventType.isEmpty()) {
            cfg.eventType = id;
        }
        cfg.videoInputChannelId = 0;

        QVector<NotificationItem> kept;
        for (const auto &n : cfg.notifications) {
            if (!methods.contains(n.method)) {
                kept.push_back(n);
            }
        }
        for (int i = 0; i < methods.size(); ++i) {
            auto *item = m_alarmTable->item(row, i + 1);
            if (item && item->checkState() == Qt::Checked) {
                kept.push_back({methods[i], methods[i], QString(), QString()});
            }
        }
        cfg.notifications = kept;
        queue.push_back(cfg);
    }

    auto sendNext = std::make_shared<std::function<void(int)>>();
    *sendNext = [this, queue, sendNext](int index) {
        if (index >= queue.size()) {
            setStatus(QStringLiteral("Saved all system alarm settings."));
            return;
        }
        const TriggerConfig &cfg = queue[index];
        const QString path = QStringLiteral("/PSIA/Custom/SelfExt/Event/triggers/%1").arg(cfg.id);
        sendPutXml(path, serializeTriggerXml(cfg), cfg.id,
                   [this, cfg, index, sendNext](bool ok) {
                       if (ok) {
                           m_systemTriggers[cfg.id] = cfg;
                           (*sendNext)(index + 1);
                       }
                   });
    };

    setStatus(QStringLiteral("Saving system alarms..."));
    (*sendNext)(0);
}

void MainWindow::sendPutXml(const QString &path, const QByteArray &xml, const QString &label,
                            std::function<void(bool ok)> onDone)
{
    QNetworkReply *reply = m_nam->put(makeRequest(path, true), xml);
    connect(reply, &QNetworkReply::finished, this, [this, reply, label, onDone]() {
        reply->deleteLater();
        const QByteArray body = reply->readAll();
        QString code, str;
        const bool hasStatus = parseResponseStatus(body, code, str);

        if (reply->error() != QNetworkReply::NoError || (hasStatus && !code.isEmpty() && code != QStringLiteral("1"))) {
            const QString msg = QStringLiteral("Failed to save %1:\n%2%3")
                                    .arg(label,
                                         reply->error() != QNetworkReply::NoError ? reply->errorString() : QString(),
                                         hasStatus ? QStringLiteral("\nDVR: %1 (%2)").arg(str, code) : QString());
            setStatus(QStringLiteral("Error saving %1").arg(label), true);
            QMessageBox::warning(this, QStringLiteral("Save Error"), msg.trimmed());
            if (onDone) {
                onDone(false);
            }
            return;
        }

        if (onDone) {
            onDone(true);
        }
    });
}

void MainWindow::loadStorage()
{
    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/ContentMgmt/Storage/hdd");
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            setStatus(QStringLiteral("Failed to load disk info: %1").arg(reply->errorString()), true);
            return;
        }
        m_hdds = parseHddListXml(reply->readAll());
        populateStorageTable(m_hdds);
    });
}

void MainWindow::populateStorageTable(const QVector<HddInfo> &hdds)
{
    m_hddTable->setRowCount(hdds.size());
    for (int r = 0; r < hdds.size(); ++r) {
        const HddInfo &h = hdds[r];
        const qint64 usedMb = qMax<qint64>(0, h.capacityMb - h.freeMb);
        const int pct = h.capacityMb > 0 ? static_cast<int>(usedMb * 100 / h.capacityMb) : 0;

        m_hddTable->setItem(r, 0, new QTableWidgetItem(QString::number(h.id)));
        m_hddTable->setItem(r, 1, new QTableWidgetItem(h.name));
        m_hddTable->setItem(r, 2, new QTableWidgetItem(h.type));
        m_hddTable->setItem(r, 3, new QTableWidgetItem(h.status));
        m_hddTable->setItem(r, 4, new QTableWidgetItem(h.property));
        m_hddTable->setItem(r, 5, new QTableWidgetItem(formatMb(h.capacityMb)));
        m_hddTable->setItem(r, 6, new QTableWidgetItem(formatMb(h.freeMb)));

        auto *bar = new QProgressBar(m_hddTable);
        bar->setRange(0, 100);
        bar->setValue(pct);
        bar->setFormat(QStringLiteral("%1% used (%2)").arg(pct).arg(formatMb(usedMb)));
        bar->setAlignment(Qt::AlignCenter);
        QString chunkColor = QStringLiteral("#2d8a4e");
        if (pct >= 95) {
            chunkColor = QStringLiteral("#c0392b");
        } else if (pct >= 80) {
            chunkColor = QStringLiteral("#d68910");
        }
        bar->setStyleSheet(QStringLiteral("QProgressBar::chunk { background-color: %1; }").arg(chunkColor));
        m_hddTable->setCellWidget(r, 7, bar);
    }
    if (!hdds.isEmpty() && m_hddTable->currentRow() < 0) {
        m_hddTable->selectRow(0);
    }
}

void MainWindow::formatSelectedDisk()
{
    if (m_formattingHddId > 0) {
        return;
    }
    const int row = m_hddTable->currentRow();
    if (row < 0 || row >= m_hdds.size()) {
        QMessageBox::information(this, QStringLiteral("Format Disk"),
                                 QStringLiteral("Select a disk from the table first."));
        return;
    }

    const HddInfo &h = m_hdds[row];
    bool ok = false;
    const QString confirm = QInputDialog::getText(
        this,
        QStringLiteral("Confirm Format Disk"),
        QStringLiteral("This will PERMANENTLY ERASE ALL RECORDINGS on:\n"
                       "  Disk %1 (%2, %3)\n\n"
                       "Type FORMAT in uppercase to confirm:")
            .arg(h.id)
            .arg(h.name, formatMb(h.capacityMb)),
        QLineEdit::Normal,
        QString(),
        &ok);
    if (!ok || confirm != QStringLiteral("FORMAT")) {
        if (ok) {
            QMessageBox::information(this, QStringLiteral("Cancelled"),
                                     QStringLiteral("Format cancelled (confirmation text did not match 'FORMAT')."));
        }
        return;
    }

    m_formattingHddId = h.id;
    m_formatBtn->setEnabled(false);
    m_formatLabel->setText(QStringLiteral("Formatting disk %1...").arg(h.id));
    m_formatLabel->setVisible(true);
    m_formatProgress->setValue(0);
    m_formatProgress->setVisible(true);
    setStatus(QStringLiteral("Formatting disk %1 (%2)...").arg(h.id).arg(h.name));

    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/ContentMgmt/Storage/hdd/%1/format").arg(h.id);
    QNetworkRequest req = makeRequest(path, true);
    req.setTransferTimeout(15000);
    QNetworkReply *reply = m_nam->put(req, QByteArray());
    connect(reply, &QNetworkReply::finished, this, [this, reply, id = h.id]() {
        reply->deleteLater();
        const QByteArray body = reply->readAll();
        QString code, str;
        const bool hasStatus = parseResponseStatus(body, code, str);

        if (reply->error() != QNetworkReply::NoError || (hasStatus && !code.isEmpty() && code != QStringLiteral("1"))) {
            const QString msg = QStringLiteral("Failed to format disk %1:\n%2%3")
                                    .arg(id)
                                    .arg(reply->error() != QNetworkReply::NoError ? reply->errorString() : QString(),
                                         hasStatus ? QStringLiteral("\nDVR: %1 (%2)").arg(str, code) : QString());
            m_formattingHddId = -1;
            m_formatBtn->setEnabled(true);
            m_formatLabel->setVisible(false);
            m_formatProgress->setVisible(false);
            setStatus(QStringLiteral("Format failed"), true);
            QMessageBox::warning(this, QStringLiteral("Format Error"), msg.trimmed());
            return;
        }

        // Start polling format progress
        QTimer::singleShot(1500, this, [this]() {
            if (m_formattingHddId > 0) {
                pollFormatStatus();
                m_formatTimer->start();
            }
        });
    });
}

void MainWindow::pollFormatStatus()
{
    if (m_formattingHddId <= 0) {
        m_formatTimer->stop();
        return;
    }

    const int id = m_formattingHddId;
    const QString path = QStringLiteral("/PSIA/Custom/SelfExt/ContentMgmt/Storage/hdd/%1/formatStatus").arg(id);
    QNetworkReply *reply = m_nam->get(makeRequest(path));
    connect(reply, &QNetworkReply::finished, this, [this, reply, id]() {
        reply->deleteLater();
        if (m_formattingHddId != id) {
            return;
        }
        if (reply->error() != QNetworkReply::NoError) {
            return;
        }

        bool formatting = false;
        int percent = 0;
        if (!parseFormatStatusXml(reply->readAll(), formatting, percent)) {
            return;
        }

        m_formatProgress->setValue(percent);
        m_formatLabel->setText(QStringLiteral("Formatting disk %1: %2%").arg(id).arg(percent));

        if (!formatting && percent >= 100) {
            m_formatTimer->stop();
            m_formattingHddId = -1;
            m_formatBtn->setEnabled(true);
            m_formatLabel->setText(QStringLiteral("Disk %1 format complete.").arg(id));
            setStatus(QStringLiteral("Disk %1 format complete.").arg(id));
            loadStorage();
        }
    });
}
