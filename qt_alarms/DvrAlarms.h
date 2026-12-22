#pragma once

#include <functional>

#include <QMainWindow>
#include <QMap>
#include <QNetworkAccessManager>
#include <QPixmap>
#include <QSet>
#include <QStringList>
#include <QVector>
#include <QWidget>

class QAuthenticator;
class QCheckBox;
class QComboBox;
class QLabel;
class QLineEdit;
class QNetworkReply;
class QProgressBar;
class QPushButton;
class QSlider;
class QSpinBox;
class QTabWidget;
class QTableWidget;
class QTimer;

struct HddInfo {
    int id = 0;
    QString name;
    QString type;
    QString status;
    QString property;
    qint64 capacityMb = 0;
    qint64 freeMb = 0;
};

struct MotionConfig {
    int channel = 1;
    bool enabled = false;
    int sensitivity = 40;
    int rows = 15;
    int cols = 22;
    QVector<quint32> rowMasks; // index 0 = rowNum 1
};

struct NotificationItem {
    QString id;
    QString method;
    QString extraTag;   // e.g. "videoInputID" or "outputIOPortID"
    QString extraValue;
};

struct TriggerConfig {
    QString id;
    QString eventType;
    int videoInputChannelId = 0; // 0 for system triggers
    QVector<NotificationItem> notifications;

    bool hasMethod(const QString &method) const;
    bool hasRecordChannel(int ch) const;
};

struct ScheduleRange {
    int dayOfWeek = 1; // 1 = Monday .. 7 = Sunday
    bool enabled = false;
    QString beginTime = QStringLiteral("00:00:00");
    QString endTime = QStringLiteral("24:00:00");
};

struct ScheduleConfig {
    QString id;
    QString eventType;
    int videoInputChannelId = 1;
    QVector<ScheduleRange> days; // 7 entries (index 0 = day 1)
    QVector<QPair<QString, QString>> holidayRanges;
};

class MotionGridWidget : public QWidget
{
    Q_OBJECT

public:
    explicit MotionGridWidget(QWidget *parent = nullptr);

    void setGridSize(int rows, int cols);
    void setRowMasks(const QVector<quint32> &masks);
    QVector<quint32> rowMasks() const;

    void setBackgroundImage(const QPixmap &pixmap);
    void setAllCells(bool enabled);

protected:
    void paintEvent(QPaintEvent *event) override;
    void mousePressEvent(QMouseEvent *event) override;
    void mouseMoveEvent(QMouseEvent *event) override;
    void mouseReleaseEvent(QMouseEvent *event) override;

private:
    QRect gridRect() const;
    bool cellAt(const QPoint &pos, int &row, int &col) const;
    void setCell(int row, int col, bool enabled);

    int m_rows = 15;
    int m_cols = 22;
    QVector<quint32> m_masks;
    QPixmap m_background;
    bool m_dragging = false;
    bool m_paintValue = true;
};

class MainWindow : public QMainWindow
{
    Q_OBJECT

public:
    explicit MainWindow(QWidget *parent = nullptr);

private slots:
    void onAuthRequired(QNetworkReply *reply, QAuthenticator *authenticator);
    void onChannelChanged();
    void loadAllForCurrentChannel();
    void loadSnapshot();
    void saveMotionAndTrigger();
    void loadSystemAlarms();
    void saveSystemAlarms();
    void loadStorage();
    void formatSelectedDisk();
    void pollFormatStatus();

private:
    void buildMotionTab(QTabWidget *tabs);
    void buildSystemAlarmsTab(QTabWidget *tabs);
    void buildStorageTab(QTabWidget *tabs);

    void fetchMotion(int ch);
    void fetchTrigger(int ch);
    void fetchSchedule(int ch);
    void fetchSystemTrigger(const QString &triggerId);

    void populateMotionUi(const MotionConfig &cfg);
    void populateTriggerUi(const TriggerConfig &cfg);
    void populateScheduleUi(const ScheduleConfig &cfg);
    void populateSystemAlarmRow(const TriggerConfig &cfg);
    void populateStorageTable(const QVector<HddInfo> &hdds);

    void sendPutXml(const QString &path, const QByteArray &xml, const QString &label,
                    std::function<void(bool ok)> onDone = nullptr);

    int currentChannel() const;
    void setStatus(const QString &text, bool isError = false);

    QNetworkAccessManager *m_nam = nullptr;
    QLabel *m_statusLabel = nullptr;

    // Motion tab widgets
    QComboBox *m_channelBox = nullptr;
    QCheckBox *m_motionEnabled = nullptr;
    QSlider *m_sensitivitySlider = nullptr;
    QSpinBox *m_sensitivitySpin = nullptr;
    MotionGridWidget *m_grid = nullptr;

    // VMD trigger notification widgets
    QCheckBox *m_vmdBeep = nullptr;
    QCheckBox *m_vmdMonitor = nullptr;
    QCheckBox *m_vmdEmail = nullptr;
    QCheckBox *m_vmdFtp = nullptr;
    QCheckBox *m_vmdCenter = nullptr;
    QVector<QCheckBox *> m_vmdRecordBoxes;

    // Schedule widgets (7 rows: Mon..Sun)
    QVector<QCheckBox *> m_dayEnabled;
    QVector<QLineEdit *> m_dayStart;
    QVector<QLineEdit *> m_dayEnd;

    // Cached current configs so unrecognized fields (e.g. IO/holidays) are preserved
    MotionConfig m_currentMotion;
    TriggerConfig m_currentVmdTrigger;
    ScheduleConfig m_currentSchedule;

    // System alarms tab
    QTableWidget *m_alarmTable = nullptr;
    QMap<QString, TriggerConfig> m_systemTriggers;
    QStringList m_systemAlarmIds;
    QStringList m_systemAlarmLabels;

    // Storage tab
    QTableWidget *m_hddTable = nullptr;
    QPushButton *m_formatBtn = nullptr;
    QProgressBar *m_formatProgress = nullptr;
    QLabel *m_formatLabel = nullptr;
    QTimer *m_formatTimer = nullptr;
    int m_formattingHddId = -1;
    QVector<HddInfo> m_hdds;
};
