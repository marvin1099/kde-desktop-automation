#include <QApplication>
#include <QByteArray>
#include <QColor>
#include <QCoreApplication>
#include <QDBusArgument>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QDBusUnixFileDescriptor>
#include <QElapsedTimer>
#include <QImage>
#include <QImageWriter>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPalette>
#include <QSaveFile>
#include <QThread>
#include <QVariantMap>
#include <QWidget>
#include <QUuid>

#include <cerrno>
#include <cmath>
#include <cstring>
#include <fcntl.h>
#include <iostream>
#include <limits>
#include <poll.h>
#include <unistd.h>

namespace
{
constexpr auto service = "org.kde.KWin.ScreenShot2";
constexpr auto objectPath = "/org/kde/KWin/ScreenShot2";
constexpr auto interfaceName = "org.kde.KWin.ScreenShot2";
constexpr int dbusTimeoutMs = 30000;
constexpr int pipeTimeoutMs = 30000;
constexpr quint64 maxPixels = 16'777'216;
constexpr quint64 maxRawBytes = 256 * 1024 * 1024;

struct CaptureRequest {
    QString mode;
    QString windowId;
    QString output;
    int x = 0;
    int y = 0;
    uint width = 0;
    uint height = 0;
    int maxWidth = 0;
    bool includeShadow = true;
    int durationMs = 2000;
};

void reportError(const QString &message)
{
    std::cerr << message.toStdString() << '\n';
}

bool parseRequest(int argc, char **argv, CaptureRequest *request)
{
    if (argc < 4) {
        reportError(QStringLiteral(
            "Usage: kde-desktop-screenshot capture-workspace --output PATH\n"
            "       kde-desktop-screenshot capture-window --window-id UUID --output PATH\n"
            "       kde-desktop-screenshot capture-area --x X --y Y --width W --height H "
            "--output PATH\n"
            "       kde-desktop-screenshot test-window --x X --y Y --width W --height H "
            "--duration MS"));
        return false;
    }

    request->mode = QString::fromLocal8Bit(argv[1]);
    if (request->mode != QStringLiteral("capture-workspace")
        && request->mode != QStringLiteral("capture-window")
        && request->mode != QStringLiteral("capture-area")
        && request->mode != QStringLiteral("test-window")) {
        reportError(QStringLiteral("Unknown screenshot operation."));
        return false;
    }

    bool hasX = false;
    bool hasY = false;
    bool hasWidth = false;
    bool hasHeight = false;
    bool hasDuration = false;
    for (int index = 2; index < argc;) {
        const QString option = QString::fromLocal8Bit(argv[index]);
        if (option == QStringLiteral("--no-shadow")) {
            request->includeShadow = false;
            index += 1;
            continue;
        }
        if (index + 1 >= argc) {
            reportError(QStringLiteral("Every option must have a value."));
            return false;
        }
        const QString value = QString::fromLocal8Bit(argv[index + 1]);
        if (option == QStringLiteral("--output")) {
            request->output = value;
        } else if (option == QStringLiteral("--window-id")) {
            request->windowId = value;
        } else if (option == QStringLiteral("--max-width")) {
            bool valid = false;
            const int parsed = value.toInt(&valid);
            if (!valid || parsed < 1 || parsed > 7680) {
                reportError(QStringLiteral("--max-width must be an integer from 1 through 7680."));
                return false;
            }
            request->maxWidth = parsed;
        } else if (option == QStringLiteral("--x")) {
            bool valid = false;
            request->x = value.toInt(&valid);
            if (!valid) {
                reportError(QStringLiteral("--x must be a signed integer."));
                return false;
            }
            hasX = true;
        } else if (option == QStringLiteral("--y")) {
            bool valid = false;
            request->y = value.toInt(&valid);
            if (!valid) {
                reportError(QStringLiteral("--y must be a signed integer."));
                return false;
            }
            hasY = true;
        } else if (option == QStringLiteral("--width")) {
            bool valid = false;
            const uint parsed = value.toUInt(&valid);
            if (!valid) {
                reportError(QStringLiteral("--width must be a positive integer."));
                return false;
            }
            request->width = parsed;
            hasWidth = true;
        } else if (option == QStringLiteral("--height")) {
            bool valid = false;
            const uint parsed = value.toUInt(&valid);
            if (!valid) {
                reportError(QStringLiteral("--height must be a positive integer."));
                return false;
            }
            request->height = parsed;
            hasHeight = true;
        } else if (option == QStringLiteral("--duration")) {
            bool valid = false;
            const int parsed = value.toInt(&valid);
            if (!valid || parsed < 100 || parsed > 10000) {
                reportError(QStringLiteral(
                    "--duration must be an integer from 100 through 10000 milliseconds."));
                return false;
            }
            request->durationMs = parsed;
            hasDuration = true;
        } else {
            reportError(QStringLiteral("Unknown screenshot option: %1").arg(option));
            return false;
        }
        index += 2;
    }

    if (request->mode == QStringLiteral("capture-window")) {
        if (QUuid(request->windowId).isNull()) {
            reportError(QStringLiteral("A valid KWin window UUID is required."));
            return false;
        }
    } else if (!request->windowId.isEmpty()) {
        reportError(QStringLiteral("--window-id is valid only for capture-window."));
        return false;
    }
    if (request->mode == QStringLiteral("capture-area")) {
        if (!hasX || !hasY || !hasWidth || !hasHeight
            || request->width == 0 || request->height == 0
            || request->width > 32'768 || request->height > 32'768
            || static_cast<quint64>(request->width) * request->height > maxPixels) {
            reportError(QStringLiteral(
                "capture-area requires signed x/y and positive bounded width/height values."));
            return false;
        }
    } else if ((hasX || hasY || hasWidth || hasHeight)
               && request->mode != QStringLiteral("test-window")) {
        reportError(QStringLiteral("Area coordinates are valid only for capture-area."));
        return false;
    }
    if (request->mode == QStringLiteral("test-window")) {
        if (request->width > 32'768 || request->height > 32'768) {
            reportError(QStringLiteral("test-window size is out of bounds."));
            return false;
        }
    } else if (hasDuration) {
        reportError(QStringLiteral("--duration is valid only for test-window."));
        return false;
    }
    if (!request->includeShadow && request->mode != QStringLiteral("capture-window")) {
        reportError(QStringLiteral("--no-shadow is valid only for capture-window."));
        return false;
    }
    if (request->mode == QStringLiteral("test-window") && !request->output.isEmpty()) {
        reportError(QStringLiteral("--output is valid only for capture modes."));
        return false;
    }
    if (request->mode != QStringLiteral("test-window") && request->output.isEmpty()) {
        reportError(QStringLiteral("An output path is required."));
        return false;
    }
    return true;
}

bool readImagePipe(int fileDescriptor, quint64 byteCount, QByteArray *bytes, QString *error)
{
    if (byteCount > maxRawBytes || byteCount > static_cast<quint64>(std::numeric_limits<int>::max())) {
        *error = QStringLiteral("KWin returned an image that exceeds the helper's size limit.");
        return false;
    }

    bytes->resize(static_cast<int>(byteCount));
    quint64 offset = 0;
    while (offset < byteCount) {
        pollfd descriptor{fileDescriptor, POLLIN, 0};
        const int ready = poll(&descriptor, 1, pipeTimeoutMs);
        if (ready < 0) {
            if (errno == EINTR) {
                continue;
            }
            *error = QStringLiteral("Could not wait for KWin screenshot data: %1")
                         .arg(QString::fromLocal8Bit(std::strerror(errno)));
            return false;
        }
        if (ready == 0) {
            *error = QStringLiteral("KWin did not finish writing the screenshot in time.");
            return false;
        }
        const ssize_t count = read(fileDescriptor,
                                   bytes->data() + offset,
                                   static_cast<size_t>(byteCount - offset));
        if (count < 0) {
            if (errno == EINTR || errno == EAGAIN) {
                continue;
            }
            *error = QStringLiteral("Could not read KWin screenshot data: %1")
                         .arg(QString::fromLocal8Bit(std::strerror(errno)));
            return false;
        }
        if (count == 0) {
            *error = QStringLiteral("KWin closed the screenshot pipe before the image was complete.");
            return false;
        }
        offset += static_cast<quint64>(count);
    }
    return true;
}

bool capture(const CaptureRequest &request, QJsonObject *result)
{
    int pipeDescriptors[2];
    if (pipe2(pipeDescriptors, O_CLOEXEC) != 0) {
        reportError(QStringLiteral("Could not create a private screenshot pipe: %1")
                        .arg(QString::fromLocal8Bit(std::strerror(errno))));
        return false;
    }

    const bool windowCapture = request.mode == QStringLiteral("capture-window");
    const bool areaCapture = request.mode == QStringLiteral("capture-area");
    QString method = QStringLiteral("CaptureWorkspace");
    if (windowCapture) {
        method = QStringLiteral("CaptureWindow");
    } else if (areaCapture) {
        method = QStringLiteral("CaptureArea");
    }
    QVariantMap options{
        {QStringLiteral("native-resolution"), true},
    };
    if (windowCapture) {
        options.insert(QStringLiteral("include-decoration"), true);
        options.insert(QStringLiteral("include-shadow"), request.includeShadow);
    }

    QDBusMessage message = QDBusMessage::createMethodCall(
        QString::fromLatin1(service),
        QString::fromLatin1(objectPath),
        QString::fromLatin1(interfaceName),
        method);
    if (windowCapture) {
        message << request.windowId;
    } else if (areaCapture) {
        message << request.x << request.y << request.width << request.height;
    }
    message << QVariant::fromValue(options)
            << QVariant::fromValue(QDBusUnixFileDescriptor(pipeDescriptors[1]));

    const QDBusMessage reply = QDBusConnection::sessionBus().call(
        message,
        QDBus::Block,
        dbusTimeoutMs);
    close(pipeDescriptors[1]);

    if (reply.type() != QDBusMessage::ReplyMessage || reply.arguments().isEmpty()) {
        close(pipeDescriptors[0]);
        const QString error = reply.errorMessage().isEmpty()
            ? QStringLiteral("KWin Screenshot2 returned no metadata.")
            : QStringLiteral("KWin Screenshot2 failed: %1 (%2)")
                  .arg(reply.errorName(), reply.errorMessage());
        reportError(error);
        return false;
    }

    const QVariant resultValue = reply.arguments().first();
    const QVariantMap metadata = resultValue.metaType() == QMetaType::fromType<QDBusArgument>()
        ? qdbus_cast<QVariantMap>(resultValue.value<QDBusArgument>())
        : resultValue.toMap();
    const QString type = metadata.value(QStringLiteral("type")).toString();
    const quint64 width = metadata.value(QStringLiteral("width")).toULongLong();
    const quint64 height = metadata.value(QStringLiteral("height")).toULongLong();
    const quint64 stride = metadata.value(QStringLiteral("stride")).toULongLong();
    const uint formatValue = metadata.value(QStringLiteral("format")).toUInt();
    const double scale = metadata.value(QStringLiteral("scale")).toDouble();
    if (type != QStringLiteral("raw") || width == 0 || height == 0
        || width > std::numeric_limits<int>::max() || height > std::numeric_limits<int>::max()
        || width * height > maxPixels || stride == 0 || stride > maxRawBytes
        || height > maxRawBytes / stride || !std::isfinite(scale) || scale <= 0) {
        close(pipeDescriptors[0]);
        reportError(QStringLiteral(
                        "KWin Screenshot2 returned invalid image metadata "
                        "(type=%1, width=%2, height=%3, stride=%4, format=%5, scale=%6).")
                        .arg(type)
                        .arg(width)
                        .arg(height)
                        .arg(stride)
                        .arg(formatValue)
                        .arg(scale));
        return false;
    }

    const auto imageFormat = static_cast<QImage::Format>(formatValue);
    const QImage formatProbe(1, 1, imageFormat);
    if (formatProbe.isNull()
        || stride < (width * static_cast<quint64>(formatProbe.depth()) + 7) / 8) {
        close(pipeDescriptors[0]);
        reportError(QStringLiteral("KWin Screenshot2 returned an unsupported raw image format."));
        return false;
    }

    QByteArray pixelBytes;
    QString pipeError;
    const bool pipeRead = readImagePipe(pipeDescriptors[0], height * stride, &pixelBytes, &pipeError);
    close(pipeDescriptors[0]);
    if (!pipeRead) {
        reportError(pipeError);
        return false;
    }

    const QImage wrapped(reinterpret_cast<const uchar *>(pixelBytes.constData()),
                         static_cast<int>(width),
                         static_cast<int>(height),
                         static_cast<qsizetype>(stride),
                         imageFormat);
    if (wrapped.isNull()) {
        reportError(QStringLiteral("Could not construct an image from KWin's raw pixels."));
        return false;
    }
    QImage image = wrapped.copy();

    qint64 effectiveWidth = static_cast<qint64>(width);
    qint64 effectiveHeight = static_cast<qint64>(height);
    double effectiveScale = scale;
    if (request.maxWidth > 0 && width > static_cast<quint64>(request.maxWidth)) {
        const QImage scaled = image.scaledToWidth(
            request.maxWidth,
            Qt::TransformationMode::SmoothTransformation);
        if (scaled.isNull() || scaled.width() < 1 || scaled.height() < 1) {
            reportError(QStringLiteral("Could not downscale the captured screenshot."));
            return false;
        }
        effectiveScale = scale * static_cast<double>(scaled.width())
            / static_cast<double>(width);
        result->insert(QStringLiteral("original_width"), static_cast<qint64>(width));
        result->insert(QStringLiteral("original_height"), static_cast<qint64>(height));
        result->insert(QStringLiteral("original_scale"), scale);
        image = scaled;
        effectiveWidth = scaled.width();
        effectiveHeight = scaled.height();
    }

    QSaveFile output(request.output);
    if (!output.open(QIODevice::WriteOnly)) {
        reportError(QStringLiteral("Could not open the screenshot output: %1")
                        .arg(output.errorString()));
        return false;
    }
    QImageWriter writer(&output, "png");
    if (!writer.write(image)) {
        output.cancelWriting();
        reportError(QStringLiteral("Could not encode the KWin image as PNG: %1")
                        .arg(writer.errorString()));
        return false;
    }
    if (!output.commit()) {
        reportError(QStringLiteral("Could not commit the PNG output: %1")
                        .arg(output.errorString()));
        return false;
    }

    result->insert(QStringLiteral("width"), effectiveWidth);
    result->insert(QStringLiteral("height"), effectiveHeight);
    result->insert(QStringLiteral("scale"), effectiveScale);
    if (request.maxWidth > 0) {
        result->insert(QStringLiteral("max_width"), request.maxWidth);
    }
    if (windowCapture) {
        const QString capturedWindowId = metadata.value(QStringLiteral("windowId")).toString();
        if (!capturedWindowId.isEmpty() && QUuid(capturedWindowId) != QUuid(request.windowId)) {
            reportError(QStringLiteral("KWin returned a different window UUID than requested."));
            return false;
        }
        result->insert(QStringLiteral("window_id"), request.windowId);
        if (!request.includeShadow) {
            result->insert(QStringLiteral("include_shadow"), false);
        }
    }
    return true;
}

bool showTestWindow(const CaptureRequest &request, QJsonObject *result)
{
    QWidget window;
    window.setWindowFlags(Qt::Tool | Qt::FramelessWindowHint
                          | Qt::WindowDoesNotAcceptFocus | Qt::WindowStaysOnTopHint);
    window.setAttribute(Qt::WA_ShowWithoutActivating);
    window.setAutoFillBackground(true);
    QPalette palette = window.palette();
    palette.setColor(QPalette::Window, QColor(0xFF, 0x00, 0xFF));
    window.setPalette(palette);
    const int width = request.width > 0 ? static_cast<int>(request.width) : 240;
    const int height = request.height > 0 ? static_cast<int>(request.height) : 140;
    window.move(request.x, request.y);
    window.resize(width, height);
    window.setWindowTitle(QStringLiteral("kde-desktop-automation wake probe"));
    window.show();

    // Keep the event loop running so the window is mapped and painted, then
    // exit on its own; the spawner never has to clean anything up.
    QElapsedTimer timer;
    timer.start();
    while (timer.elapsed() < request.durationMs) {
        QCoreApplication::processEvents(QEventLoop::AllEvents, 50);
        QThread::msleep(20);
    }

    result->insert(QStringLiteral("test_window"), true);
    result->insert(QStringLiteral("x"), request.x);
    result->insert(QStringLiteral("y"), request.y);
    result->insert(QStringLiteral("width"), width);
    result->insert(QStringLiteral("height"), height);
    result->insert(QStringLiteral("duration_ms"), static_cast<qint64>(request.durationMs));
    return true;
}

} // namespace

int main(int argc, char **argv)
{
    if (argc > 1 && QString::fromLocal8Bit(argv[1]) == QStringLiteral("test-window")) {
        QApplication application(argc, argv);
        CaptureRequest request;
        if (!parseRequest(argc, argv, &request)) {
            return 2;
        }
        QJsonObject metadata;
        if (!showTestWindow(request, &metadata)) {
            return 1;
        }
        std::cout << QJsonDocument(metadata).toJson(QJsonDocument::Compact).constData() << '\n';
        return 0;
    }

    QCoreApplication application(argc, argv);
    CaptureRequest request;
    if (!parseRequest(argc, argv, &request)) {
        return 2;
    }

    QJsonObject metadata;
    if (!capture(request, &metadata)) {
        return 1;
    }
    std::cout << QJsonDocument(metadata).toJson(QJsonDocument::Compact).constData() << '\n';
    return 0;
}
