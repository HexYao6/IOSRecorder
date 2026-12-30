#import "HTTPServer.h"
#import "DeviceIdentity.h"
#import "Logger.h"
#import "RecorderCore.h"
#import "ScreenInfo.h"

#import <arpa/inet.h>
#import <errno.h>
#import <netinet/in.h>
#import <string.h>
#import <sys/socket.h>
#import <sys/time.h>
#import <unistd.h>

static const NSUInteger kIORecorderMaxHeaderBytes = 64 * 1024;
static const NSUInteger kIORecorderMaxBodyBytes = 1024 * 1024;

@interface IORecorderHTTPServer ()

@property (nonatomic, assign) int listenFD;
@property (nonatomic, assign, readwrite, getter=isRunning) BOOL running;
@property (nonatomic, assign, readwrite) uint16_t port;

@end

@implementation IORecorderHTTPServer

+ (instancetype)sharedServer {
    static IORecorderHTTPServer *server = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        server = [[IORecorderHTTPServer alloc] init];
    });
    return server;
}

- (instancetype)init {
    self = [super init];
    if (self) {
        _listenFD = -1;
        _running = NO;
        _port = 0;
    }
    return self;
}

- (BOOL)startOnPort:(uint16_t)port error:(NSError **)error {
    if (self.running) {
        return YES;
    }

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        if (error) {
            *error = [NSError errorWithDomain:NSPOSIXErrorDomain
                                         code:errno
                                     userInfo:@{NSLocalizedDescriptionKey: @"socket() failed"}];
        }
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
        int saved = errno;
        close(fd);
        if (error) {
            *error = [NSError errorWithDomain:NSPOSIXErrorDomain
                                         code:saved
                                     userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"bind() failed: %s", strerror(saved)]}];
        }
        return NO;
    }

    if (listen(fd, 16) != 0) {
        int saved = errno;
        close(fd);
        if (error) {
            *error = [NSError errorWithDomain:NSPOSIXErrorDomain
                                         code:saved
                                     userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"listen() failed: %s", strerror(saved)]}];
        }
        return NO;
    }

    self.listenFD = fd;
    self.port = port;
    self.running = YES;
    [NSThread detachNewThreadSelector:@selector(acceptLoop) toTarget:self withObject:nil];
    return YES;
}

- (void)stop {
    if (!self.running) {
        return;
    }
    self.running = NO;
    int fd = self.listenFD;
    self.listenFD = -1;
    if (fd >= 0) {
        shutdown(fd, SHUT_RDWR);
        close(fd);
    }
}

- (void)acceptLoop {
    @autoreleasepool {
        while (self.running) {
            int clientFD = accept(self.listenFD, NULL, NULL);
            if (clientFD < 0) {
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
            setsockopt(clientFD, SOL_SOCKET, SO_NOSIGPIPE, &nosigpipe, sizeof(nosigpipe));
            @autoreleasepool {
                [self handleClient:clientFD];
            }
            close(clientFD);
        }
    }
}

static BOOL IORecorderReadRequest(int fd, NSString **outHeaderText, NSData **outBody, BOOL *outTooLarge, BOOL *outEmpty) {
    NSMutableData *buffer = [NSMutableData data];
    NSData *separator = [@"\r\n\r\n" dataUsingEncoding:NSASCIIStringEncoding];
    NSRange separatorRange = NSMakeRange(NSNotFound, 0);
    uint8_t chunk[4096];

    while (separatorRange.location == NSNotFound) {
        ssize_t n = recv(fd, chunk, sizeof(chunk), 0);
        if (n <= 0) {
            // Nothing at all arrived before EOF/timeout: this is a bare TCP
            // probe (tunnel health check) rather than a malformed request.
            if (outEmpty) {
                *outEmpty = (buffer.length == 0);
            }
            return NO;
        }
        [buffer appendBytes:chunk length:(NSUInteger)n];
        separatorRange = [buffer rangeOfData:separator options:0 range:NSMakeRange(0, buffer.length)];
        if (separatorRange.location == NSNotFound && buffer.length > kIORecorderMaxHeaderBytes) {
            if (outTooLarge) {
                *outTooLarge = YES;
            }
            return NO;
        }
    }

    NSUInteger headerLength = separatorRange.location + separatorRange.length;
    NSString *headerText = [[NSString alloc] initWithData:[buffer subdataWithRange:NSMakeRange(0, headerLength)]
                                                 encoding:NSUTF8StringEncoding];
    if (headerText.length == 0) {
        return NO;
    }

    NSUInteger contentLength = 0;
    for (NSString *line in [headerText componentsSeparatedByString:@"\r\n"]) {
        NSRange colon = [line rangeOfString:@":"];
        if (colon.location == NSNotFound) {
            continue;
        }
        NSString *name = [[line substringToIndex:colon.location] lowercaseString];
        if ([name isEqualToString:@"content-length"]) {
            NSString *value = [[line substringFromIndex:colon.location + 1]
                stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
            contentLength = (NSUInteger)value.integerValue;
        }
    }

    if (contentLength > kIORecorderMaxBodyBytes) {
        if (outTooLarge) {
            *outTooLarge = YES;
        }
        return NO;
    }

    NSMutableData *body = [NSMutableData dataWithData:[buffer subdataWithRange:NSMakeRange(headerLength, buffer.length - headerLength)]];
    while (body.length < contentLength) {
        ssize_t n = recv(fd, chunk, sizeof(chunk), 0);
        if (n <= 0) {
            return NO;
        }
        [body appendBytes:chunk length:(NSUInteger)n];
    }
    if (body.length > contentLength) {
        [body setLength:contentLength];
    }

    if (outHeaderText) {
        *outHeaderText = headerText;
    }
    if (outBody) {
        *outBody = [body copy];
    }
    return YES;
}

static void IORecorderWriteAll(int fd, const uint8_t *bytes, size_t length) {
    size_t sent = 0;
    while (sent < length) {
        ssize_t n = send(fd, bytes + sent, length - sent, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) {
                continue;
            }
            break;
        }
        sent += (size_t)n;
    }
}

static NSString *IORecorderReasonPhrase(int status) {
    switch (status) {
        case 200: return @"OK";
        case 400: return @"Bad Request";
        case 404: return @"Not Found";
        case 405: return @"Method Not Allowed";
        case 409: return @"Conflict";
        case 413: return @"Payload Too Large";
        default: return @"Internal Server Error";
    }
}

- (void)sendResponseOnFD:(int)fd status:(int)status body:(NSData *)body contentType:(NSString *)contentType {
    NSString *head = [NSString stringWithFormat:
        @"HTTP/1.1 %d %@\r\n"
         "Content-Type: %@\r\n"
         "Content-Length: %lu\r\n"
         "Connection: close\r\n"
         "Cache-Control: no-store\r\n"
         "\r\n",
        status, IORecorderReasonPhrase(status), contentType, (unsigned long)body.length];
    NSMutableData *response = [NSMutableData dataWithData:[head dataUsingEncoding:NSUTF8StringEncoding]];
    if (body.length > 0) {
        [response appendData:body];
    }
    IORecorderWriteAll(fd, response.bytes, response.length);
    IORecorderLog(@"HTTP -> %d %@ (%lu bytes)", status, IORecorderReasonPhrase(status), (unsigned long)body.length);
}

- (void)sendJSONOnFD:(int)fd status:(int)status object:(NSDictionary *)object {
    NSData *body = [NSJSONSerialization dataWithJSONObject:object options:0 error:nil];
    if (!body) {
        body = [@"{\"error\":{\"code\":\"internal_error\",\"message\":\"failed to encode response\"}}" dataUsingEncoding:NSUTF8StringEncoding];
    }
    [self sendResponseOnFD:fd status:status body:body contentType:@"application/json; charset=utf-8"];
}

- (void)sendErrorOnFD:(int)fd status:(int)status code:(NSString *)code message:(NSString *)message {
    [self sendJSONOnFD:fd status:status object:@{@"error": @{@"code": code ?: @"internal_error", @"message": message ?: @""}}];
}

- (void)handleClient:(int)fd {
    struct timeval timeout;
    timeout.tv_sec = 5;
    timeout.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));

    NSString *headerText = nil;
    NSData *body = nil;
    BOOL tooLarge = NO;
    BOOL emptyRequest = NO;
    if (!IORecorderReadRequest(fd, &headerText, &body, &tooLarge, &emptyRequest)) {
        if (emptyRequest) {
            // Port probe / connect-and-close: drop silently, no 400 in the log.
            return;
        }
        if (tooLarge) {
            [self sendErrorOnFD:fd status:413 code:@"payload_too_large" message:@"request exceeds size limit"];
        } else {
            [self sendErrorOnFD:fd status:400 code:@"bad_request" message:@"malformed or incomplete HTTP request"];
        }
        return;
    }

    NSArray<NSString *> *lines = [headerText componentsSeparatedByString:@"\r\n"];
    NSString *requestLine = lines.count > 0 ? lines[0] : @"";
    NSArray<NSString *> *parts = [requestLine componentsSeparatedByString:@" "];
    if (parts.count < 3) {
        [self sendErrorOnFD:fd status:400 code:@"bad_request" message:@"invalid request line"];
        return;
    }

    NSString *method = parts[0];
    NSString *path = parts[1];
    NSRange queryRange = [path rangeOfString:@"?"];
    if (queryRange.location != NSNotFound) {
        path = [path substringToIndex:queryRange.location];
    }
    IORecorderLog(@"HTTP <- %@ %@ (body=%lu bytes)", method, path, (unsigned long)body.length);

    IORecorderCore *core = [IORecorderCore sharedCore];

    if ([path isEqualToString:@"/health"]) {
        if (![method isEqualToString:@"GET"]) {
            [self sendErrorOnFD:fd status:405 code:@"method_not_allowed" message:@"use GET /health"];
            return;
        }
        NSDictionary *status = [core status];
        NSMutableDictionary *health = [NSMutableDictionary dictionaryWithDictionary:@{
            @"status": @"ok",
            @"service": @"IOSRecorder",
            @"version": IORecorderVersionString,
            @"port": @(self.port),
            @"process_id": @(IORecorderProcessID()),
            @"bundle_id": IORecorderBundleIdentifier(),
            @"system_version": IORecorderSystemVersion(),
            @"recording": status[@"recording"] ?: @NO,
            @"session_id": status[@"session_id"] ?: [NSNull null],
        }];
        NSDictionary *screen = IORecorderScreenInfo();
        if (screen.count > 0) {
            health[@"screen"] = screen;
        }
        [self sendJSONOnFD:fd status:200 object:health];
        return;
    }

    if ([path isEqualToString:@"/record/start"]) {
        if (![method isEqualToString:@"POST"]) {
            [self sendErrorOnFD:fd status:405 code:@"method_not_allowed" message:@"use POST /record/start"];
            return;
        }
        if (body.length == 0) {
            [self sendErrorOnFD:fd status:400 code:@"invalid_json" message:@"request body must be a JSON object"];
            return;
        }
        id parsed = [NSJSONSerialization JSONObjectWithData:body options:0 error:nil];
        if (![parsed isKindOfClass:[NSDictionary class]]) {
            [self sendErrorOnFD:fd status:400 code:@"invalid_json" message:@"request body must be a JSON object"];
            return;
        }
        NSDictionary *request = (NSDictionary *)parsed;
        NSError *coreError = nil;
        NSDictionary *result = [core startRecordingWithOptions:request error:&coreError];
        if (!result) {
            int statusCode = 500;
            if (coreError.code == IORecorderErrorAlreadyRecording
                || coreError.code == IORecorderErrorNoClientConnected
                || coreError.code == IORecorderErrorClientNotAuthorized) {
                statusCode = 409;
            } else if (coreError.code == IORecorderErrorInvalidScope
                       || coreError.code == IORecorderErrorInvalidEvents
                       || coreError.code == IORecorderErrorInvalidPauseThreshold
                       || coreError.code == IORecorderErrorInvalidIdleTimeout
                       || coreError.code == IORecorderErrorInvalidMaxDuration
                       || coreError.code == IORecorderErrorInvalidMaxActions) {
                statusCode = 400;
            }
            NSString *code = coreError.userInfo[@"code"] ?: @"internal_error";
            [self sendErrorOnFD:fd status:statusCode code:code message:coreError.localizedDescription];
            return;
        }
        [self sendJSONOnFD:fd status:200 object:result];
        return;
    }

    if ([path isEqualToString:@"/record/stop"]) {
        if (![method isEqualToString:@"POST"]) {
            [self sendErrorOnFD:fd status:405 code:@"method_not_allowed" message:@"use POST /record/stop"];
            return;
        }
        NSError *coreError = nil;
        NSDictionary *result = [core stopRecordingWithError:&coreError];
        if (!result) {
            int statusCode = (coreError.code == IORecorderErrorNotRecording) ? 409 : 500;
            NSString *code = coreError.userInfo[@"code"] ?: @"internal_error";
            [self sendErrorOnFD:fd status:statusCode code:code message:coreError.localizedDescription];
            return;
        }
        [self sendJSONOnFD:fd status:200 object:result];
        return;
    }

    if ([path isEqualToString:@"/record/status"]) {
        if (![method isEqualToString:@"GET"]) {
            [self sendErrorOnFD:fd status:405 code:@"method_not_allowed" message:@"use GET /record/status"];
            return;
        }
        [self sendJSONOnFD:fd status:200 object:[core status]];
        return;
    }

    if ([path isEqualToString:@"/record/export"]) {
        if (![method isEqualToString:@"GET"]) {
            [self sendErrorOnFD:fd status:405 code:@"method_not_allowed" message:@"use GET /record/export"];
            return;
        }
        NSError *coreError = nil;
        NSDictionary *document = [core exportRecordingWithError:&coreError];
        if (!document) {
            int statusCode = (coreError.code == IORecorderErrorNoSession) ? 404 : 500;
            NSString *code = coreError.userInfo[@"code"] ?: @"internal_error";
            [self sendErrorOnFD:fd status:statusCode code:code message:coreError.localizedDescription];
            return;
        }
        [self sendJSONOnFD:fd status:200 object:document];
        return;
    }

    [self sendErrorOnFD:fd status:404 code:@"not_found" message:@"unknown endpoint"];
}

@end
