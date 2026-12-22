#pragma once

#include <QElapsedTimer>
#include <QMainWindow>
#include <QMediaPlayer>
#include <QNetworkAccessManager>
#include <QPixmap>
#include <QPointer>
#include <QTimer>
#include <QVector>
#include <QWidget>

class QButtonGroup;
class QComboBox;
class QGridLayout;
class QLabel;
class QNetworkReply;
class QPushButton;
class QStackedWidget;
class QVideoWidget;

enum class StreamMode {
    Rtsp,
    Snapshot
};

class CameraTile : public QWidget
{
    Q_OBJECT

public:
    explicit CameraTile(int slotIndex, int initialCam, QNetworkAccessManager *nam, QWidget *parent = nullptr);
    ~CameraTile() override;

    int currentCamera() const;
    void setCamera(int cam, bool restart = false);

    void startStream(bool substream, StreamMode mode, int delayMs = 0);
    void stopStream();

signals:
    void doubleClicked(int slotIndex);

protected:
    bool eventFilter(QObject *watched, QEvent *event) override;
    void resizeEvent(QResizeEvent *event) override;

private slots:
    void onCameraChanged();
    void onRtspError(QMediaPlayer::Error error, const QString &errorString);
    void onMediaStatusChanged(QMediaPlayer::MediaStatus status);
    void onPlaybackStateChanged(QMediaPlayer::PlaybackState state);
    void requestSnapshot();
    void onSnapshotFinished();

private:
    int channelId() const;
    void startRtsp();
    void startSnapshot();
    void scheduleReconnect(const QString &reason);
    void checkWatchdog();
    void updateSnapshotPixmap();

    int m_slotIndex = 0;
    bool m_active = false;
    bool m_substream = true;
    StreamMode m_mode = StreamMode::Rtsp;
    int m_retryCount = 0;
    bool m_sawFrame = false;

    QComboBox *m_camBox = nullptr;
    QLabel *m_statusLabel = nullptr;
    QStackedWidget *m_stack = nullptr;
    QVideoWidget *m_videoWidget = nullptr;
    QLabel *m_snapshotLabel = nullptr;
    QPixmap m_lastPixmap;

    QMediaPlayer *m_player = nullptr;
    QTimer *m_startTimer = nullptr;
    QTimer *m_reconnectTimer = nullptr;
    QTimer *m_watchdogTimer = nullptr;
    QElapsedTimer m_frameTimer;

    QNetworkAccessManager *m_nam = nullptr;
    QTimer *m_snapshotTimer = nullptr;
    QPointer<QNetworkReply> m_activeReply;
};

class MainWindow : public QMainWindow
{
    Q_OBJECT

public:
    explicit MainWindow(QWidget *parent = nullptr);
    ~MainWindow() override;

protected:
    void closeEvent(QCloseEvent *event) override;

private slots:
    void setLayoutCount(int count);
    void restartActiveStreams();
    void toggleZoom(int slotIndex);
    void onAuthRequired(QNetworkReply *reply, QAuthenticator *authenticator);

private:
    bool isSubstream() const;
    StreamMode currentMode() const;

    int m_layoutCount = 4;
    int m_prevLayoutCount = 4;
    int m_prevSlot0Cam = 1;

    QNetworkAccessManager *m_nam = nullptr;
    QButtonGroup *m_layoutGroup = nullptr;
    QComboBox *m_streamBox = nullptr;
    QComboBox *m_modeBox = nullptr;
    QGridLayout *m_grid = nullptr;
    QVector<CameraTile *> m_tiles;
};
