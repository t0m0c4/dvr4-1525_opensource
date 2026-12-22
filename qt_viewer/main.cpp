#include "DvrViewer.h"

#include <QApplication>
#include <QIcon>

int main(int argc, char *argv[])
{
    // Prefer Qt's FFmpeg backend and force RTSP over TCP to prevent packet loss / demux failures.
    qputenv("QT_MEDIA_BACKEND", "ffmpeg");
    if (qEnvironmentVariableIsEmpty("QT_FFMPEG_RTSP_TRANSPORT")) {
        qputenv("QT_FFMPEG_RTSP_TRANSPORT", "tcp");
    }

    QApplication app(argc, argv);
    app.setWindowIcon(QIcon(QStringLiteral(":/app.png")));
    MainWindow window;
    window.show();
    return app.exec();
}
