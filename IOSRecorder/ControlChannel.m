#import "ControlChannel.h"
#import "Logger.h"
#import "RecorderCore.h"

#import <arpa/inet.h>
#import <errno.h>
#import <netinet/in.h>
#import <stdlib.h>
#import <string.h>
#import <sys/socket.h>
#import <sys/time.h>
#import <unistd.h>

static const uint16_t kIORecorderControlPort = 18082;
static const size_t kIORecorderControlMaxLineBytes = 64 * 1024;
static const double kIORecorderControlPingTimeout = 5.0;
static const double kIORecorderControlDiscardGrace = 5.0;
// A live client pings every ~1.2s; if the current connection has been silent
// this long it is a stale socket (e.g. the console process was killed and the
// USB tunnel has not propagated the FIN yet) and a new client may take over.
static const double kIORecorderControlStaleAfter = 2.0;

@interface IORecorderControlChannel : NSObject
@property (nonatomic, assign) int listenFD;
@property (nonatomic, assign) int clientFD;
@property (nonatomic, copy) NSString *clientID;
@property (nonatomic, assign, getter=isRunning) BOOL running;
@end

@implementation IORecorderControlChannel {
    NSLock *_lock;
    double _lastClientRecvUptime;
}

+ (instancetype)shared {
    static IORecorderControlChannel *channel = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        channel = [[IORecorderControlChannel alloc] init];
    });
    return channel;
}

- (instancetype)init {
    self = [super init];
    if (self) {
        _lock = [[NSLock alloc] init];
        _listenFD = -1;
        _clientFD = -1;
    }
    return self;
}

- (void)writeAll:(const void *)bytes length:(size_t)length toFD:(int)fd {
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

- (void)sendObject:(NSDictionary *)object toFD:(int)fd {
    if (fd < 0 || !object) {
        return;
    }
    NSData *json = [NSJSONSerialization dataWithJSONObject:object options:0 error:nil];
    if (json == nil) {
        return;
    }
    NSMutableData *line = [json mutableCopy];
    [line appendBytes:"\n" length:1];
    @synchronized (self) {
        [self writeAll:line.bytes length:line.length toFD:fd];
    }
}

- (void)pushEvent:(NSDictionary *)event {
    @synchronized (self) {
        int fd = self.clientFD;
        if (fd >= 0) {
            NSMutableDictionary *message = [event mutableCopy];
            message[@"kind"] = @"event";
            [self sendObject:message toFD:fd];
        }
    }
}

- (BOOL)startOnPort:(uint16_t)port {
    if (self.running) {
        return YES;
    }
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        return NO;
    }
    int reuse = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_len = sizeof(addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        IORecorderLog(@"control bind failed errno=%d", errno);
        close(fd);
        return NO;
    }
    if (listen(fd, 4) != 0) {
        close(fd);
        return NO;
    }
    self.listenFD = fd;
    self.running = YES;
    [NSThread detachNewThreadSelector:@selector(acceptLoop) toTarget:self withObject:nil];
    return YES;
}

- (void)acceptLoop {
    @autoreleasepool {
        while (self.running) {
            int client = accept(self.listenFD, NULL, NULL);
            if (client < 0) {
                if (!self.running) {
                    break;
                }
                if (errno == EINTR) {
                    continue;
                }
                [NSThread sleepForTimeInterval:0.05];
                continue;
            }
            int nosigpipe = 1;
            setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &nosigpipe, sizeof(nosigpipe));
            int yes = 1;
            setsockopt(client, SOL_SOCKET, SO_KEEPALIVE, &yes, sizeof(yes));
            // Serve every connection on its own thread so one idle/stale client
            // can never block a new console from connecting.
            NSThread *worker = [[NSThread alloc] initWithTarget:self
                                                       selector:@selector(serveClient:)
                                                         object:@(client)];
            worker.name = @"iosrecorder-control-client";
            [worker start];
        }
    }
}

- (void)serveClient:(NSNumber *)boxedFD {
    @autoreleasepool {
        int fd = [boxedFD intValue];
        [self handleClient:fd];
        close(fd);
    }
}

- (void)scheduleDiscardIfNeededForClient:(NSString *)disconnectedClient {
    __weak IORecorderControlChannel *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(kIORecorderControlDiscardGrace * NSEC_PER_SEC)),
                   dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), ^{
        IORecorderControlChannel *strongSelf = weakSelf;
        if (strongSelf == nil) {
            return;
        }
        BOOL stillDisconnected = NO;
        [strongSelf->_lock lock];
        stillDisconnected = (strongSelf.clientFD < 0 || ![strongSelf.clientID isEqualToString:disconnectedClient]);
        [strongSelf->_lock unlock];
        if (stillDisconnected && [[IORecorderCore sharedCore] isRecordingSession]) {
            IORecorderLog(@"control lease lost for %@ past grace; discarding recording", disconnectedClient);
            [[IORecorderCore sharedCore] discardRecordingWithReason:@"client_disconnected"];
        }
    });
}

- (void)handleClient:(int)fd {
    @autoreleasepool {
        char *buffer = (char *)malloc(kIORecorderControlMaxLineBytes);
        if (buffer == NULL) {
            return;
        }
        size_t length = 0;
        BOOL handshakeDone = NO;
        NSString *clientID = nil;
        double lastRecv = [NSProcessInfo processInfo].systemUptime;
        struct timeval tv = { 0, 500 * 1000 };
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        while (self.running) {
            ssize_t n = recv(fd, buffer + length, kIORecorderControlMaxLineBytes - 1 - length, 0);
            if (n <= 0) {
                if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
                    if ([NSProcessInfo processInfo].systemUptime - lastRecv > kIORecorderControlPingTimeout) {
                        IORecorderLog(@"control client %@ ping timeout", clientID ?: @"?");
                        break;
                    }
                    continue;
                }
                break;
            }
            lastRecv = [NSProcessInfo processInfo].systemUptime;
            [self->_lock lock];
            if (self.clientFD == fd) {
                _lastClientRecvUptime = lastRecv;
            }
            [self->_lock unlock];
            length += (size_t)n;
            buffer[length] = '\0';
            char *newline = memchr(buffer, '\n', length);
            while (newline != NULL) {
                size_t lineLen = (size_t)(newline - buffer);
                NSData *lineData = [NSData dataWithBytes:buffer length:lineLen];
                id parsed = [NSJSONSerialization JSONObjectWithData:lineData options:0 error:nil];
                if (![parsed isKindOfClass:[NSDictionary class]]) {
                    [self sendObject:@{@"ok": @NO, @"error": @"bad_json"} toFD:fd];
                } else {
                    NSDictionary *message = (NSDictionary *)parsed;
                    NSString *kind = message[@"kind"];
                    if ([kind isEqualToString:@"hello"]) {
                        NSString *cid = message[@"client_id"];
                        if (![cid isKindOfClass:[NSString class]] || cid.length == 0
                            || ![message[@"v"] isKindOfClass:[NSNumber class]] || [message[@"v"] intValue] != 1) {
                            [self sendObject:@{@"ok": @NO, @"error": @"bad_hello"} toFD:fd];
                            break;
                        }
                        double now = lastRecv;
                        [self->_lock lock];
                        int previousFD = -1;
                        NSString *previousClient = nil;
                        if (self.clientFD >= 0 && self.clientFD != fd) {
                            double idle = now - _lastClientRecvUptime;
                            if (idle < kIORecorderControlStaleAfter) {
                                [self->_lock unlock];
                                [self sendObject:@{@"ok": @NO, @"error": @"already_connected"} toFD:fd];
                                break;
                            }
                            // The previous client stopped talking (dead console
                            // behind the USB tunnel): take over its slot.
                            previousFD = self.clientFD;
                            previousClient = [self.clientID copy];
                        }
                        BOOL resumed = (previousClient != nil && [previousClient isEqualToString:cid]);
                        self.clientFD = fd;
                        self.clientID = cid;
                        _lastClientRecvUptime = now;
                        [self->_lock unlock];
                        if (previousFD >= 0) {
                            shutdown(previousFD, SHUT_RDWR);
                        }
                        handshakeDone = YES;
                        clientID = cid;
                        if (resumed) {
                            IORecorderLog(@"control client %@ reattached within grace", cid);
                        } else if (previousClient != nil) {
                            IORecorderLog(@"control client %@ replaced by %@ (stale)", previousClient, cid);
                        } else {
                            IORecorderLog(@"control client %@ connected", cid);
                        }
                        [self sendObject:@{@"ok": @YES, @"lease_ms": @(5000)} toFD:fd];
                        IORecorderControlPushEvent(@{@"event": @"state", @"status": [[IORecorderCore sharedCore] status] ?: @{}});
                        if (previousFD >= 0 && !resumed && [[IORecorderCore sharedCore] isRecordingSession]) {
                            // A different console took over; the old recording
                            // lost its owner and must not keep running.
                            IORecorderLog(@"control client %@ superseded; discarding recording", previousClient ?: @"?");
                            [[IORecorderCore sharedCore] discardRecordingWithReason:@"client_disconnected" source:@"superseded"];
                        }
                    } else if (!handshakeDone) {
                        [self sendObject:@{@"ok": @NO, @"error": @"hello_required"} toFD:fd];
                        break;
                    } else if ([kind isEqualToString:@"ping"]) {
                        [self sendObject:@{@"kind": @"pong", @"ts": @([[NSDate date] timeIntervalSince1970])} toFD:fd];
                    } else {
                        [self sendObject:@{@"ok": @NO, @"error": @"unsupported"} toFD:fd];
                    }
                }
                memmove(buffer, newline + 1, length - lineLen - 1);
                length -= lineLen + 1;
                buffer[length] = '\0';
                newline = memchr(buffer, '\n', length);
            }
            if (length >= kIORecorderControlMaxLineBytes - 1) {
                IORecorderLog(@"control line too large; dropping client");
                break;
            }
        }
        BOOL wasCurrent = NO;
        [self->_lock lock];
        if (self.clientFD == fd) {
            self.clientFD = -1;
            self.clientID = nil;
            wasCurrent = YES;
        }
        [self->_lock unlock];
        free(buffer);
        if (wasCurrent && clientID != nil) {
            IORecorderLog(@"control client %@ disconnected", clientID);
            [self scheduleDiscardIfNeededForClient:clientID];
        }
    }
}

- (BOOL)isAuthorizedClient:(NSString *)clientID {
    [_lock lock];
    BOOL ok = (self.clientFD >= 0 && self.clientID.length > 0
               && [clientID isKindOfClass:[NSString class]]
               && [self.clientID isEqualToString:clientID]);
    [_lock unlock];
    return ok;
}

- (NSString *)currentClientID {
    [_lock lock];
    NSString *cid = self.clientID;
    [_lock unlock];
    return cid;
}

@end

void IORecorderControlStartServer(void) {
    IORecorderControlChannel *channel = [IORecorderControlChannel shared];
    if ([channel startOnPort:kIORecorderControlPort]) {
        IORecorderLog(@"control channel listening on 127.0.0.1:%u", kIORecorderControlPort);
    }
}

BOOL IORecorderControlIsClientAuthorized(NSString *clientID) {
    return [[IORecorderControlChannel shared] isAuthorizedClient:clientID];
}

NSString *IORecorderControlCurrentClientID(void) {
    return [[IORecorderControlChannel shared] currentClientID];
}

void IORecorderControlPushEvent(NSDictionary *event) {
    [[IORecorderControlChannel shared] pushEvent:event];
}
