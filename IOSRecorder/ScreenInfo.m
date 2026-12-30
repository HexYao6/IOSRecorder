#import "ScreenInfo.h"
#import <UIKit/UIKit.h>
#import <math.h>
#import <pthread.h>

static NSDictionary *gScreenInfo = nil;
static pthread_once_t gScreenInfoOnce = PTHREAD_ONCE_INIT;

static double IORecorderRound2(double value) {
    return round(value * 100.0) / 100.0;
}

static void IORecorderReadScreenInfo(void) {
    void (^read)(void) = ^{
        UIScreen *screen = [UIScreen mainScreen];
        if (screen == nil) {
            return;
        }
        CGRect points = screen.bounds;
        CGRect pixels = screen.nativeBounds;
        CGFloat scale = screen.scale;
        if (points.size.width <= 0.0 || points.size.height <= 0.0 || pixels.size.width <= 0.0 || pixels.size.height <= 0.0) {
            return;
        }
        gScreenInfo = @{
            @"points_width": @(IORecorderRound2(points.size.width)),
            @"points_height": @(IORecorderRound2(points.size.height)),
            @"pixels_width": @(IORecorderRound2(pixels.size.width)),
            @"pixels_height": @(IORecorderRound2(pixels.size.height)),
            @"scale": @(IORecorderRound2(scale)),
        };
    };
    if ([NSThread isMainThread]) {
        read();
    } else {
        // UIScreen is a UIKit object; read it on the main thread.
        dispatch_sync(dispatch_get_main_queue(), read);
    }
}

NSDictionary *IORecorderScreenInfo(void) {
    pthread_once(&gScreenInfoOnce, IORecorderReadScreenInfo);
    NSDictionary *info = gScreenInfo;
    return info != nil ? info : @{};
}
