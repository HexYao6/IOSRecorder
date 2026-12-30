#import "IPCTransport.h"
#import "Logger.h"
#import "RecorderCore.h"

#import <dispatch/dispatch.h>
#import <errno.h>
#import <stdlib.h>
#import <string.h>
#import <sys/socket.h>
#import <sys/stat.h>
#import <sys/time.h>
#import <sys/un.h>
#import <unistd.h>

static NSString * const kIORecorderIPCSocketPath = @"/var/mobile/Library/IOSRecorder/ipc.sock";
static const int kIORecorderIPCProtocolVersion = 1;
// A 4096-point swipe (0.4.4 cap) serialises to ~70 KB per 1024 points with
// NSJSONSerialization's 17-digit doubles, i.e. ~280 KB at the cap. The old
// 64 KB buffer silently truncated long swipes (server answered "empty"),
// dropping the action and leaving a fake multi-second pause in the export.
static const size_t kIORecorderIPCMaxMessageBytes = 512 * 1024;

static void IORecorderIPCWriteAll(int fd, const void *bytes, size_t length) {
    const uint8_t *cursor = (const uint8_t *)bytes;
    size_t sent = 0;
    while (sent < length) {
        ssize_t n = send(fd, cursor + sent, length - sent, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) {
                continue;
            }
            break;
        }
        sent += (size_t)n;
    }
}

static void IORecorderIPCHandleClient(int fd) {
    @autoreleasepool {
        struct timeval tv = { 2, 0 };
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

        char *buffer = (char *)malloc(kIORecorderIPCMaxMessageBytes);
        if (buffer == NULL) {
            const char *nomem = "{\"ok\":false,\"error\":\"nomem\"}\n";
            IORecorderIPCWriteAll(fd, nomem, strlen(nomem));
            return;
        }
        size_t length = 0;
        while (length < kIORecorderIPCMaxMessageBytes - 1) {
            ssize_t n = recv(fd, buffer + length, kIORecorderIPCMaxMessageBytes - 1 - length, 0);
            if (n <= 0) {
                break;
            }
            length += (size_t)n;
            if (memchr(buffer, '\n', length) != NULL) {
                break;
            }
        }

        const char *reply = "{\"ok\":false,\"error\":\"empty\"}\n";
        if (length > 0) {
            if (memchr(buffer, '\n', length) == NULL) {
                reply = "{\"ok\":false,\"error\":\"too_large\"}\n";
                IORecorderLog(@"IPC message too large/truncated (%zu bytes, limit %zu)", length, kIORecorderIPCMaxMessageBytes);
            } else {
                NSData *data = [NSData dataWithBytes:buffer length:length];
                id parsed = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
                if ([parsed isKindOfClass:[NSDictionary class]]) {
                    NSDictionary *message = (NSDictionary *)parsed;
                    NSNumber *version = message[@"v"];
                    NSString *kind = message[@"kind"];
                    if ([version isKindOfClass:[NSNumber class]] && version.intValue == kIORecorderIPCProtocolVersion
                        && [kind isKindOfClass:[NSString class]] && ([kind isEqualToString:@"action"] || [kind isEqualToString:@"activity"])) {
if ([kind isEqualToString:@"activity"]) {
                        NSString *touchID = message[@"touch_id"];
                        NSString *touchState = message[@"state"];
                        if ([touchID isKindOfClass:[NSString class]] && [touchState isKindOfClass:[NSString class]]) {
                            [[IORecorderCore sharedCore] handleActivity:touchID state:touchState];
                            reply = "{\"ok\":true}\n";
                        } else {
                            reply = "{\"ok\":false,\"error\":\"bad_activity\"}\n";
                        }
                    } else {
    NSDictionary *action = message[@"action"];
                            BOOL accepted = [[IORecorderCore sharedCore] ingestAction:action];
                            if (accepted) {
                                reply = "{\"ok\":true}\n";
                            } else {
                                reply = "{\"ok\":false,\"error\":\"dropped\"}\n";
                            }
                    }
                    } else {
                        reply = "{\"ok\":false,\"error\":\"unsupported\"}\n";
                    }
                }
            }
        }
        IORecorderIPCWriteAll(fd, reply, strlen(reply));
        free(buffer);
    }
}

void IORecorderIPCStartServer(void) {
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        NSFileManager *fm = [NSFileManager defaultManager];
        NSString *dir = [kIORecorderIPCSocketPath stringByDeletingLastPathComponent];
        [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];

        const char *path = kIORecorderIPCSocketPath.fileSystemRepresentation;
        unlink(path);

        int fd = socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) {
            IORecorderLog(@"IPC server socket failed errno=%d", errno);
            return;
        }

        struct sockaddr_un addr;
        memset(&addr, 0, sizeof(addr));
        addr.sun_len = sizeof(addr);
        addr.sun_family = AF_UNIX;
        strlcpy(addr.sun_path, path, sizeof(addr.sun_path));

        if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
            int saved = errno;
            close(fd);
            IORecorderLog(@"IPC server bind failed errno=%d(%s)", saved, strerror(saved));
            return;
        }
        chmod(path, 0777);

        if (listen(fd, 16) != 0) {
            int saved = errno;
            close(fd);
            IORecorderLog(@"IPC server listen failed errno=%d(%s)", saved, strerror(saved));
            return;
        }

        IORecorderLog(@"IPC server listening path=%@", kIORecorderIPCSocketPath);

        [NSThread detachNewThreadWithBlock:^{
            @autoreleasepool {
                while (1) {
                    int client = accept(fd, NULL, NULL);
                    if (client < 0) {
                        if (errno == EINTR) {
                            continue;
                        }
                        [NSThread sleepForTimeInterval:0.05];
                        continue;
                    }
                    int nosigpipe = 1;
                    setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &nosigpipe, sizeof(nosigpipe));
                    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), ^{
                        @autoreleasepool {
                            IORecorderIPCHandleClient(client);
                            close(client);
                        }
                    });
                }
            }
        }];
    });
}

BOOL IORecorderIPCSendAction(NSDictionary *action) {
    if (![action isKindOfClass:[NSDictionary class]]) {
        return NO;
    }
    NSDictionary *message = @{
        @"v": @(kIORecorderIPCProtocolVersion),
        @"kind": @"action",
        @"action": action,
    };
    NSData *json = [NSJSONSerialization dataWithJSONObject:message options:0 error:nil];
    if (json == nil) {
        return NO;
    }
    NSMutableData *payload = [json mutableCopy];
    [payload appendBytes:"\n" length:1];

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        return NO;
    }
    struct timeval tv = { 2, 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_len = sizeof(addr);
    addr.sun_family = AF_UNIX;
    strlcpy(addr.sun_path, kIORecorderIPCSocketPath.fileSystemRepresentation, sizeof(addr.sun_path));

    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        int saved = errno;
        close(fd);
        IORecorderLog(@"IPC connect failed errno=%d(%s)", saved, strerror(saved));
        return NO;
    }

    IORecorderIPCWriteAll(fd, payload.bytes, payload.length);

    char reply[256];
    ssize_t n = recv(fd, reply, sizeof(reply) - 1, 0);
    close(fd);
    if (n <= 0) {
        return NO;
    }
    reply[n] = '\0';
    NSString *text = [NSString stringWithUTF8String:reply];
    if ([text rangeOfString:@"\"ok\":true"].location != NSNotFound) {
        return YES;
    }
    NSString *trimmed = [text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    IORecorderLog(@"IPC reply rejected: %@", trimmed);
    return NO;
}

static dispatch_queue_t IORecorderIPCQueue(void) {
    static dispatch_queue_t queue = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        queue = dispatch_queue_create("com.hexy.iosrecorder.ipc", DISPATCH_QUEUE_SERIAL);
    });
    return queue;
}

void IORecorderIPCDispatchAction(NSDictionary *action) {
    NSDictionary *copy = [action copy];
    dispatch_async(IORecorderIPCQueue(), ^{
        @autoreleasepool {
            if (!IORecorderIPCSendAction(copy)) {
                IORecorderLog(@"IPC action ignored (duplicate or filtered) type=%@ bundle=%@", copy[@"type"], copy[@"bundle_id"]);
            }
        }
    });
}

static BOOL IORecorderIPCSendActivityNow(NSString *touchID, NSString *state) {
    NSDictionary *message = @{
        @"v": @(kIORecorderIPCProtocolVersion),
        @"kind": @"activity",
        @"touch_id": touchID ?: @"",
        @"state": state ?: @"ping",
    };
    NSData *json = [NSJSONSerialization dataWithJSONObject:message options:0 error:nil];
    if (json == nil) {
        return NO;
    }
    NSMutableData *payload = [json mutableCopy];
    [payload appendBytes:"\n" length:1];
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        return NO;
    }
    struct timeval tv = { 1, 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_len = sizeof(addr);
    addr.sun_family = AF_UNIX;
    strlcpy(addr.sun_path, kIORecorderIPCSocketPath.fileSystemRepresentation, sizeof(addr.sun_path));
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return NO;
    }
    IORecorderIPCWriteAll(fd, payload.bytes, payload.length);
    char reply[64];
    ssize_t n = recv(fd, reply, sizeof(reply) - 1, 0);
    close(fd);
    return n > 0;
}

void IORecorderIPCDispatchActivity(NSString *touchID, NSString *state) {
    NSString *touchCopy = [touchID copy];
    NSString *stateCopy = [state copy];
    dispatch_async(IORecorderIPCQueue(), ^{
        @autoreleasepool {
            IORecorderIPCSendActivityNow(touchCopy, stateCopy);
        }
    });
}
