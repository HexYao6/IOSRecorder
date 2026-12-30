#import "Logger.h"
#import <dispatch/dispatch.h>
#import <fcntl.h>
#import <stdarg.h>
#import <string.h>
#import <sys/stat.h>
#import <unistd.h>

NSString * const IORecorderVersionString = @"0.4.6";

NSString *IORecorderDataDirectory(void) {
    return @"/var/mobile/Library/IOSRecorder";
}

static void IORecorderEnsureDataDirectory(void) {
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        NSFileManager *fm = [NSFileManager defaultManager];
        [fm createDirectoryAtPath:IORecorderDataDirectory()
            withIntermediateDirectories:YES
                             attributes:nil
                                  error:nil];
    });
}

static const off_t kIORecorderMaxLogBytes = 512 * 1024;

// Rotates a log file to <name>.1 once it exceeds the size cap so the tweak's
// on-device footprint stays bounded (device keeps no history).
static void IORecorderRotateLogIfNeeded(NSString *path) {
    struct stat st;
    if (stat(path.fileSystemRepresentation, &st) != 0 || st.st_size < kIORecorderMaxLogBytes) {
        return;
    }
    NSString *archive = [path stringByAppendingString:@".1"];
    rename(path.fileSystemRepresentation, archive.fileSystemRepresentation);
}

void IORecorderAppendLine(NSString *fileName, NSString *line) {
    @autoreleasepool {
        IORecorderEnsureDataDirectory();
        NSString *path = [IORecorderDataDirectory() stringByAppendingPathComponent:fileName];
        IORecorderRotateLogIfNeeded(path);
        NSData *data = [line dataUsingEncoding:NSUTF8StringEncoding];
        if (data.length == 0) {
            return;
        }
        int fd = open(path.fileSystemRepresentation, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd < 0) {
            return;
        }
        const uint8_t *cursor = (const uint8_t *)data.bytes;
        size_t remaining = data.length;
        while (remaining > 0) {
            ssize_t n = write(fd, cursor, remaining);
            if (n <= 0) {
                break;
            }
            cursor += n;
            remaining -= (size_t)n;
        }
        close(fd);
    }
}

void IORecorderLog(NSString *format, ...) {
    @autoreleasepool {
        va_list args;
        va_start(args, format);
        NSString *message = [[NSString alloc] initWithFormat:format arguments:args];
        va_end(args);

        NSLog(@"[IOSRecorder] %@", message);

        NSString *line = [NSString stringWithFormat:@"%@|%@\n", [NSDate date], message];
        IORecorderAppendLine(@"service.log", line);
    }
}
