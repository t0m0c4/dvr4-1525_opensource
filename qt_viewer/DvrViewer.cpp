#include "DvrViewer.h"

#include <QAuthenticator>
#include <QButtonGroup>
#include <QCloseEvent>
#include <QComboBox>
#include <QEvent>
#include <QGridLayout>
#include <QHBoxLayout>
#include <QLabel>
#include <QMouseEvent>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QPushButton>
#include <QResizeEvent>
#include <QSizePolicy>
#include <QStackedWidget>
#include <QUrl>
#include <QVBoxLayout>
#include <QVideoFrame>
#include <QVideoSink>
#include <QVideoWidget>

namespace {
constexpr const char *kDvrIp = "192.168.0.228";
constexpr int kHttpPort = 85;
constexpr int kRtspPort = 554;
constexpr const char *kUsername = "admin";
constexpr const char *kPassword = "12345";
constexpr int kSnapshotIntervalMs = 250;   // ~4 FPS per camera
constexpr int kReconnectBaseMs = 2000;     // initial retry delay
constexpr int kReconnectMaxMs = 5000;      // max retry delay
constexpr int kStartStaggerMs = 150;       // gently stagger opening multiple RTSP streams
constexpr int kWatchdogIntervalMs = 1000;
constexpr qint64 kFrameTimeoutMs = 10000;  // restart if no decoded frame for 10s
constexpr int kCameras[] = {1, 2, 3, 4};

QUrl buildRtspUrl(int ch)
{
    QUrl url;
    url.setScheme(QStringLiteral("rtsp"));
    url.setHost(QString::fromLatin1(kDvrIp));
    url.setPort(kRtspPort);
    url.setUserName(QString::fromLatin1(kUsername));
    url.setPassword(QString::fromLatin1(kPassword));
    url.setPath(QStringLiteral("/PSIA/Streaming/channels/%1").arg(ch));
    return url;
}

QUrl buildSnapshotUrl(int ch)
{
    QUrl url;
    url.setScheme(QStringLiteral("http"));
    url.setHost(QString::fromLatin1(kDvrIp));
    url.setPort(kHttpPort);
    url.setPath(QStringLiteral("/PSIA/Streaming/channels/%1/picture").arg(ch));
    return url;
}
} // namespace

CameraTile::CameraTile(int slotIndex, int initialCam, QNetworkAccessManager *nam, QWidget *parent)
    : QWidget(parent)
    , m_slotIndex(slotIndex)
    , m_nam(nam)
{
    auto *layout = new QVBoxLayout(this);
    layout->setContentsMargins(2, 2, 2, 2);
    layout->setSpacing(2);

    auto *headerWidget = new QWidget(this);
    headerWidget->setStyleSheet(QStringLiteral("background-color: #222; color: #eee;"));
    auto *header = new QHBoxLayout(headerWidget);
    header->setContentsMargins(4, 2, 4, 2);
    header->setSpacing(6);

    m_camBox = new QComboBox(headerWidget);
    for (int cam : kCameras) {
        m_camBox->addItem(QStringLiteral("Camera %1").arg(cam), cam);
    }
    const int initialIdx = m_camBox->findData(initialCam);
    if (initialIdx >= 0) {
        m_camBox->setCurrentIndex(initialIdx);
    }
    connect(m_camBox, &QComboBox::currentIndexChanged, this, &CameraTile::onCameraChanged);

    m_statusLabel = new QLabel(QStringLiteral("Idle"), headerWidget);
    m_statusLabel->setStyleSheet(QStringLiteral("color: #ccc; font-size: 11px;"));

    header->addWidget(m_camBox);
    header->addStretch(1);
    header->addWidget(m_statusLabel);

    m_stack = new QStackedWidget(this);
    m_stack->setMinimumSize(160, 120);

    m_videoWidget = new QVideoWidget(m_stack);
    m_videoWidget->setStyleSheet(QStringLiteral("background-color: #111;"));
    m_videoWidget->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Ignored);
    m_videoWidget->installEventFilter(this);

    m_snapshotLabel = new QLabel(QStringLiteral("No signal"), m_stack);
    m_snapshotLabel->setAlignment(Qt::AlignCenter);
    m_snapshotLabel->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Ignored);
    m_snapshotLabel->setStyleSheet(QStringLiteral("background-color: #111; color: #aaa; font-size: 13px;"));
    m_snapshotLabel->installEventFilter(this);

    m_stack->addWidget(m_videoWidget);   // index 0: RTSP
    m_stack->addWidget(m_snapshotLabel); // index 1: Snapshot

    layout->addWidget(headerWidget);
    layout->addWidget(m_stack, 1);

    m_player = new QMediaPlayer(this);
    m_player->setVideoOutput(m_videoWidget);
    connect(m_player, &QMediaPlayer::errorOccurred, this, &CameraTile::onRtspError);
    connect(m_player, &QMediaPlayer::mediaStatusChanged, this, &CameraTile::onMediaStatusChanged);
    connect(m_player, &QMediaPlayer::playbackStateChanged, this, &CameraTile::onPlaybackStateChanged);

    if (QVideoSink *sink = m_videoWidget->videoSink()) {
        connect(sink, &QVideoSink::videoFrameChanged, this, [this](const QVideoFrame &frame) {
            if (!m_active || m_mode != StreamMode::Rtsp || !frame.isValid()) {
                return;
            }
            m_frameTimer.restart();
            if (!m_sawFrame) {
                m_sawFrame = true;
                m_retryCount = 0;
                m_statusLabel->setText(QStringLiteral("Live RTSP (%1)").arg(channelId()));
            }
        });
    }

    m_startTimer = new QTimer(this);
    m_startTimer->setSingleShot(true);
    connect(m_startTimer, &QTimer::timeout, this, [this]() {
        if (!m_active) {
            return;
        }
        if (m_mode == StreamMode::Rtsp) {
            startRtsp();
        } else {
            startSnapshot();
        }
    });

    m_reconnectTimer = new QTimer(this);
    m_reconnectTimer->setSingleShot(true);
    connect(m_reconnectTimer, &QTimer::timeout, this, [this]() {
        if (m_active && m_mode == StreamMode::Rtsp) {
            startRtsp();
        }
    });

    m_watchdogTimer = new QTimer(this);
    m_watchdogTimer->setInterval(kWatchdogIntervalMs);
    connect(m_watchdogTimer, &QTimer::timeout, this, &CameraTile::checkWatchdog);

    m_snapshotTimer = new QTimer(this);
    m_snapshotTimer->setInterval(kSnapshotIntervalMs);
    connect(m_snapshotTimer, &QTimer::timeout, this, &CameraTile::requestSnapshot);
}

CameraTile::~CameraTile()
{
    stopStream();
}

int CameraTile::currentCamera() const
{
    return m_camBox->currentData().toInt();
}

void CameraTile::setCamera(int cam, bool restart)
{
    const int idx = m_camBox->findData(cam);
    if (idx < 0) {
        return;
    }
    const bool prevBlocked = m_camBox->blockSignals(!restart);
    m_camBox->setCurrentIndex(idx);
    m_camBox->blockSignals(prevBlocked);
}

int CameraTile::channelId() const
{
    return currentCamera() * 100 + (m_substream ? 2 : 1);
}

void CameraTile::startStream(bool substream, StreamMode mode, int delayMs)
{
    stopStream();
    m_active = true;
    m_substream = substream;
    m_mode = mode;
    m_retryCount = 0;

    if (delayMs > 0) {
        if (m_mode == StreamMode::Rtsp) {
            m_stack->setCurrentIndex(0);
        }
        m_statusLabel->setText(QStringLiteral("Connecting (%1)...").arg(channelId()));
        m_startTimer->start(delayMs);
        return;
    }

    if (m_mode == StreamMode::Rtsp) {
        startRtsp();
    } else {
        startSnapshot();
    }
}

void CameraTile::stopStream()
{
    m_active = false;
    m_sawFrame = false;
    m_startTimer->stop();
    m_reconnectTimer->stop();
    m_watchdogTimer->stop();
    m_snapshotTimer->stop();

    if (m_activeReply) {
        m_activeReply->abort();
        m_activeReply->deleteLater();
        m_activeReply = nullptr;
    }

    m_player->stop();
    m_player->setSource(QUrl());
    m_lastPixmap = QPixmap();
    m_snapshotLabel->clear();
    m_snapshotLabel->setText(QStringLiteral("Stopped"));
    m_statusLabel->setText(QStringLiteral("Stopped"));
}

void CameraTile::startRtsp()
{
    const int ch = channelId();
    m_sawFrame = false;
    m_stack->setCurrentIndex(0);
    m_reconnectTimer->stop();

    // Ensure any previous broken demuxer instance is fully released first.
    m_player->stop();
    m_player->setSource(QUrl());

    if (m_retryCount > 0) {
        m_statusLabel->setText(QStringLiteral("Reconnecting RTSP (%1) #%2...").arg(ch).arg(m_retryCount));
    } else {
        m_statusLabel->setText(QStringLiteral("Connecting RTSP (%1)...").arg(ch));
    }

    m_frameTimer.restart();
    m_watchdogTimer->start();
    m_player->setSource(buildRtspUrl(ch));
    m_player->play();
}

void CameraTile::scheduleReconnect(const QString &reason)
{
    if (!m_active || m_mode != StreamMode::Rtsp || m_reconnectTimer->isActive()) {
        return;
    }
    m_sawFrame = false;
    m_watchdogTimer->stop();
    m_player->stop();
    m_player->setSource(QUrl());

    ++m_retryCount;
    const int delay = qMin(kReconnectBaseMs + (m_retryCount - 1) * 750, kReconnectMaxMs);
    m_statusLabel->setText(
        QStringLiteral("%1 (%2) — retrying #%3...").arg(reason).arg(channelId()).arg(m_retryCount));
    m_reconnectTimer->start(delay);
}

void CameraTile::checkWatchdog()
{
    if (!m_active || m_mode != StreamMode::Rtsp || m_reconnectTimer->isActive()) {
        return;
    }
    if (m_frameTimer.elapsed() > kFrameTimeoutMs) {
        scheduleReconnect(m_sawFrame ? QStringLiteral("Stream stalled") : QStringLiteral("RTSP timeout"));
    }
}

void CameraTile::startSnapshot()
{
    const int ch = channelId();
    m_stack->setCurrentIndex(1);
    m_lastPixmap = QPixmap();
    m_snapshotLabel->clear();
    m_snapshotLabel->setText(QStringLiteral("Connecting Camera %1...").arg(currentCamera()));
    m_statusLabel->setText(QStringLiteral("Snapshot (%1)").arg(ch));
    requestSnapshot();
    m_snapshotTimer->start();
}

void CameraTile::onCameraChanged()
{
    if (m_active) {
        startStream(m_substream, m_mode);
    }
}

void CameraTile::onRtspError(QMediaPlayer::Error error, const QString &errorString)
{
    Q_UNUSED(error);
    const QString detail = errorString.isEmpty() ? QStringLiteral("Stream error") : errorString;
    scheduleReconnect(detail);
}

void CameraTile::onMediaStatusChanged(QMediaPlayer::MediaStatus status)
{
    if (!m_active || m_mode != StreamMode::Rtsp) {
        return;
    }
    const int ch = channelId();
    switch (status) {
    case QMediaPlayer::LoadingMedia:
    case QMediaPlayer::BufferingMedia:
        if (!m_sawFrame) {
            m_statusLabel->setText(QStringLiteral("Buffering RTSP (%1)...").arg(ch));
        }
        break;
    case QMediaPlayer::BufferedMedia:
        if (m_sawFrame) {
            m_statusLabel->setText(QStringLiteral("Live RTSP (%1)").arg(ch));
        }
        break;
    case QMediaPlayer::StalledMedia:
        m_statusLabel->setText(QStringLiteral("Stalled RTSP (%1)...").arg(ch));
        break;
    case QMediaPlayer::EndOfMedia:
        scheduleReconnect(QStringLiteral("Stream ended"));
        break;
    case QMediaPlayer::InvalidMedia:
        scheduleReconnect(QStringLiteral("Invalid stream"));
        break;
    default:
        break;
    }
}

void CameraTile::onPlaybackStateChanged(QMediaPlayer::PlaybackState state)
{
    if (!m_active || m_mode != StreamMode::Rtsp) {
        return;
    }
    if (state == QMediaPlayer::PlayingState && m_sawFrame) {
        m_statusLabel->setText(QStringLiteral("Live RTSP (%1)").arg(channelId()));
    }
}

void CameraTile::requestSnapshot()
{
    if (!m_active || m_mode != StreamMode::Snapshot || m_activeReply) {
        return;
    }

    QNetworkRequest request(buildSnapshotUrl(channelId()));
    request.setAttribute(QNetworkRequest::CacheLoadControlAttribute, QNetworkRequest::AlwaysNetwork);
    request.setTransferTimeout(4000);

    m_activeReply = m_nam->get(request);
    connect(m_activeReply, &QNetworkReply::finished, this, &CameraTile::onSnapshotFinished);
}

void CameraTile::onSnapshotFinished()
{
    QNetworkReply *reply = m_activeReply;
    m_activeReply = nullptr;
    if (!reply) {
        return;
    }
    reply->deleteLater();

    if (!m_active || m_mode != StreamMode::Snapshot) {
        return;
    }

    if (reply->error() != QNetworkReply::NoError) {
        m_statusLabel->setText(QStringLiteral("Snapshot error (%1): %2")
                                   .arg(channelId())
                                   .arg(reply->errorString()));
        return;
    }

    const QByteArray bytes = reply->readAll();
    QPixmap pixmap;
    if (pixmap.loadFromData(bytes, "JPEG")) {
        m_lastPixmap = pixmap;
        updateSnapshotPixmap();
        m_statusLabel->setText(QStringLiteral("Live Snapshot (%1)").arg(channelId()));
    } else {
        m_statusLabel->setText(QStringLiteral("Invalid JPEG (%1)").arg(channelId()));
    }
}

void CameraTile::updateSnapshotPixmap()
{
    if (m_lastPixmap.isNull()) {
        return;
    }
    m_snapshotLabel->setPixmap(
        m_lastPixmap.scaled(m_snapshotLabel->size(), Qt::KeepAspectRatio, Qt::SmoothTransformation));
}

bool CameraTile::eventFilter(QObject *watched, QEvent *event)
{
    if (watched == m_snapshotLabel && event->type() == QEvent::Resize) {
        updateSnapshotPixmap();
    }
    if ((watched == m_videoWidget || watched == m_snapshotLabel) &&
        event->type() == QEvent::MouseButtonDblClick) {
        auto *me = static_cast<QMouseEvent *>(event);
        if (me->button() == Qt::LeftButton) {
            emit doubleClicked(m_slotIndex);
            return true;
        }
    }
    return QWidget::eventFilter(watched, event);
}

void CameraTile::resizeEvent(QResizeEvent *event)
{
    QWidget::resizeEvent(event);
    if (m_mode == StreamMode::Snapshot) {
        updateSnapshotPixmap();
    }
}

MainWindow::MainWindow(QWidget *parent)
    : QMainWindow(parent)
    , m_nam(new QNetworkAccessManager(this))
{
    setWindowTitle(QStringLiteral("Swann DVR Viewer (%1)").arg(QString::fromLatin1(kDvrIp)));
    resize(1024, 680);
    setStyleSheet(QStringLiteral("QMainWindow { background-color: #181818; }"));

    connect(m_nam, &QNetworkAccessManager::authenticationRequired,
            this, &MainWindow::onAuthRequired);

    auto *central = new QWidget(this);
    setCentralWidget(central);
    auto *root = new QVBoxLayout(central);
    root->setContentsMargins(6, 6, 6, 6);
    root->setSpacing(6);

    auto *bar = new QHBoxLayout();
    bar->setSpacing(8);

    auto *viewLabel = new QLabel(QStringLiteral("View:"), central);
    viewLabel->setStyleSheet(QStringLiteral("color: #eee;"));
    bar->addWidget(viewLabel);

    m_layoutGroup = new QButtonGroup(this);
    for (int count : {1, 2, 4}) {
        auto *btn = new QPushButton(count == 1 ? QStringLiteral("1 Cam")
                                               : QStringLiteral("%1 Cams").arg(count),
                                    central);
        btn->setCheckable(true);
        btn->setStyleSheet(QStringLiteral(
            "QPushButton { background: #333; color: #eee; padding: 4px 10px; border: 1px solid #555; }"
            "QPushButton:checked { background: #2d6cdf; border-color: #5b93f5; }"));
        m_layoutGroup->addButton(btn, count);
        bar->addWidget(btn);
    }
    connect(m_layoutGroup, &QButtonGroup::idClicked, this, &MainWindow::setLayoutCount);

    bar->addSpacing(12);

    auto *streamLabel = new QLabel(QStringLiteral("Stream:"), central);
    streamLabel->setStyleSheet(QStringLiteral("color: #eee;"));
    bar->addWidget(streamLabel);

    m_streamBox = new QComboBox(central);
    m_streamBox->addItem(QStringLiteral("Sub (352x240, light)"), true);
    m_streamBox->addItem(QStringLiteral("Main (704x480, HQ)"), false);
    connect(m_streamBox, &QComboBox::currentIndexChanged, this, &MainWindow::restartActiveStreams);
    bar->addWidget(m_streamBox);

    auto *modeLabel = new QLabel(QStringLiteral("Mode:"), central);
    modeLabel->setStyleSheet(QStringLiteral("color: #eee;"));
    bar->addWidget(modeLabel);

    m_modeBox = new QComboBox(central);
    m_modeBox->addItem(QStringLiteral("RTSP (live video)"), static_cast<int>(StreamMode::Rtsp));
    m_modeBox->addItem(QStringLiteral("Snapshot (JPEG poll)"), static_cast<int>(StreamMode::Snapshot));
    connect(m_modeBox, &QComboBox::currentIndexChanged, this, &MainWindow::restartActiveStreams);
    bar->addWidget(m_modeBox);

    bar->addStretch(1);

    auto *hint = new QLabel(QStringLiteral("Double-click a tile to zoom  |  Qt 6"), central);
    hint->setStyleSheet(QStringLiteral("color: #777; font-size: 11px;"));
    bar->addWidget(hint);

    root->addLayout(bar);

    auto *gridWidget = new QWidget(central);
    m_grid = new QGridLayout(gridWidget);
    m_grid->setContentsMargins(0, 0, 0, 0);
    m_grid->setSpacing(4);
    root->addWidget(gridWidget, 1);

    for (int i = 0; i < 4; ++i) {
        auto *tile = new CameraTile(i, kCameras[i], m_nam, gridWidget);
        connect(tile, &CameraTile::doubleClicked, this, &MainWindow::toggleZoom);
        m_tiles.push_back(tile);
    }

    setLayoutCount(4);
}

MainWindow::~MainWindow()
{
    for (CameraTile *tile : m_tiles) {
        tile->stopStream();
    }
}

void MainWindow::closeEvent(QCloseEvent *event)
{
    for (CameraTile *tile : m_tiles) {
        tile->stopStream();
    }
    QMainWindow::closeEvent(event);
}

bool MainWindow::isSubstream() const
{
    return m_streamBox->currentData().toBool();
}

StreamMode MainWindow::currentMode() const
{
    return static_cast<StreamMode>(m_modeBox->currentData().toInt());
}

void MainWindow::setLayoutCount(int count)
{
    m_layoutCount = count;
    if (auto *btn = m_layoutGroup->button(count)) {
        btn->setChecked(true);
    }

    for (CameraTile *tile : m_tiles) {
        m_grid->removeWidget(tile);
        tile->hide();
    }
    for (int i = 0; i < 2; ++i) {
        m_grid->setRowStretch(i, 0);
        m_grid->setColumnStretch(i, 0);
    }

    QVector<QPair<int, int>> positions;
    if (count == 1) {
        positions = {{0, 0}};
        m_grid->setRowStretch(0, 1);
        m_grid->setColumnStretch(0, 1);
    } else if (count == 2) {
        positions = {{0, 0}, {0, 1}};
        m_grid->setRowStretch(0, 1);
        m_grid->setColumnStretch(0, 1);
        m_grid->setColumnStretch(1, 1);
    } else {
        positions = {{0, 0}, {0, 1}, {1, 0}, {1, 1}};
        m_grid->setRowStretch(0, 1);
        m_grid->setRowStretch(1, 1);
        m_grid->setColumnStretch(0, 1);
        m_grid->setColumnStretch(1, 1);
    }

    for (int i = 0; i < m_tiles.size(); ++i) {
        CameraTile *tile = m_tiles[i];
        if (i < count) {
            m_grid->addWidget(tile, positions[i].first, positions[i].second);
            tile->show();
            const int delay = (currentMode() == StreamMode::Rtsp) ? i * kStartStaggerMs : 0;
            tile->startStream(isSubstream(), currentMode(), delay);
        } else {
            tile->stopStream();
        }
    }
}

void MainWindow::restartActiveStreams()
{
    for (int i = 0; i < m_tiles.size(); ++i) {
        if (i < m_layoutCount) {
            const int delay = (currentMode() == StreamMode::Rtsp) ? i * kStartStaggerMs : 0;
            m_tiles[i]->startStream(isSubstream(), currentMode(), delay);
        }
    }
}

void MainWindow::toggleZoom(int slotIndex)
{
    if (m_layoutCount > 1) {
        m_prevLayoutCount = m_layoutCount;
        m_prevSlot0Cam = m_tiles[0]->currentCamera();
        const int targetCam = m_tiles[slotIndex]->currentCamera();
        m_tiles[0]->setCamera(targetCam, false);
        setLayoutCount(1);
    } else {
        m_tiles[0]->setCamera(m_prevSlot0Cam, false);
        setLayoutCount(m_prevLayoutCount);
    }
}

void MainWindow::onAuthRequired(QNetworkReply *reply, QAuthenticator *authenticator)
{
    Q_UNUSED(reply);
    authenticator->setUser(QString::fromLatin1(kUsername));
    authenticator->setPassword(QString::fromLatin1(kPassword));
}
