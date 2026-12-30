#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#include <unistd.h>

#import "IOSRecorder/ControlChannel.h"
#import "IOSRecorder/DeviceIdentity.h"
#import "IOSRecorder/HTTPServer.h"
#import "IOSRecorder/IPCTransport.h"
#import "IOSRecorder/Logger.h"
#import "IOSRecorder/RecorderCore.h"
#import "IOSRecorder/TouchCapture.h"

static const uint16_t kIOSRecorderHTTPPort = 18080;

static void IOSRecorderRecordInit(void) {
    NSString *bundle = IORecorderBundleIdentifier();

    @autoreleasepool {
        NSString *line = [NSString stringWithFormat:@"%@|stage=initialized|pid=%d|bundle=%@|version=%@\n",
                          [NSDate date], getpid(), bundle, IORecorderVersionString];
        IORecorderAppendLine(@"init.log", line);
        NSLog(@"[IOSRecorder] %@", line);
    }

    if ([bundle isEqualToString:@"com.apple.springboard"]) {
        @autoreleasepool {
            NSFileManager *fm = [NSFileManager defaultManager];
            NSString *dir = IORecorderDataDirectory();
            [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];

            NSDictionary *info = @{
                @"bundle_id": bundle,
                @"process_id": @(getpid()),
                @"timestamp": @([[NSDate date] timeIntervalSince1970]),
                @"stage": @"initialized",
                @"version": IORecorderVersionString,
            };
            NSData *json = [NSJSONSerialization dataWithJSONObject:info options:NSJSONWritingPrettyPrinted error:nil];
            if (json) {
                [json writeToFile:[dir stringByAppendingPathComponent:@"last_init.json"] atomically:YES];
            }

            IORecorderResetRecordingState();

            NSError *serverError = nil;
            if ([[IORecorderHTTPServer sharedServer] startOnPort:kIOSRecorderHTTPPort error:&serverError]) {
                IORecorderLog(@"HTTP server listening on 127.0.0.1:%u", kIOSRecorderHTTPPort);
            } else {
                IORecorderLog(@"HTTP server failed to start: %@", serverError.localizedDescription);
            }

            IORecorderIPCStartServer();
            IORecorderControlStartServer();
            IORecorderCoreRegisterSleepObservers();
        }
    }

    IORecorderTouchCaptureInstall();
}

%ctor {
    IOSRecorderRecordInit();
}
