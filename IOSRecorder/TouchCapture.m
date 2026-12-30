#import "TouchCapture.h"
#import "DeviceIdentity.h"
#import "EventClassifier.h"
#import "IPCTransport.h"
#import "Logger.h"
#import "RecorderCore.h"

#import <UIKit/UIKit.h>
#import <dispatch/dispatch.h>
#import <math.h>
#import <objc/runtime.h>
#import <unistd.h>

@interface IORecorderTouchState : NSObject
@property (nonatomic, assign) NSTimeInterval startTimestamp;
@property (nonatomic, assign) NSTimeInterval startEpoch;
@property (nonatomic, assign) CGPoint startNormalized;
@property (nonatomic, assign) CGSize windowSize;
@property (nonatomic, assign) double maxDisplacement;
@property (nonatomic, assign) unsigned long long touchSequence;
@property (nonatomic, strong) NSMutableArray<NSValue *> *pathSamples;
@property (nonatomic, strong) NSMutableArray<NSNumber *> *pathTimes;
@property (nonatomic, assign) CGPoint lastPathSample;
@property (nonatomic, assign) double sampleStep;
@end

@implementation IORecorderTouchState
@end

static NSMutableDictionary<NSValue *, IORecorderTouchState *> *gTouchStates = nil;
static NSString *gCaptureBundleID = nil;
static IMP gOriginalSendEvent = NULL;
static unsigned long long gTouchSequence = 0;
static NSMutableSet<NSString *> *gLoggedFrontmostBundles = nil;

// Invoke a no-argument selector returning an object via IMP, avoiding
// performSelector ARC/undeclared-selector warnings. Used only on main thread.
static id IOSBInvokeNoArg(id target, NSString *selectorName) {
    if (target == nil) {
        return nil;
    }
    SEL sel = NSSelectorFromString(selectorName);
    if (![target respondsToSelector:sel]) {
        return nil;
    }
    IMP imp = [target methodForSelector:sel];
    if (imp == NULL) {
        return nil;
    }
    return ((id (*)(id, SEL))imp)(target, sel);
}

// Apps not listed in IOSRecorder.plist are not injected, so SpringBoard's copy is
// the only copy of their gestures and its bundle_id would otherwise be
// com.apple.springboard. Resolve the frontmost application from SpringBoard on
// the main thread so exported bundle_id reflects the real foreground app.
static NSString *IORecorderFrontmostAppBundleID(void) {
    if (![NSThread isMainThread]) {
        return nil;
    }
    @try {
        id sb = [UIApplication sharedApplication];
        Class controllerClass = NSClassFromString(@"SBApplicationController");
        id controller = controllerClass ? IOSBInvokeNoArg(controllerClass, @"sharedInstance") : nil;

        NSArray *targets = @[sb ?: (id)[NSNull null], controller ?: (id)[NSNull null]];
        NSArray<NSString *> *selectors = @[@"_accessibilityFrontMostApplication",
                                           @"frontmostApplication",
                                           @"frontMostApplication"];
        for (id target in targets) {
            if ([target isKindOfClass:[NSNull class]]) {
                continue;
            }
            for (NSString *selName in selectors) {
                id app = IOSBInvokeNoArg(target, selName);
                if (app == nil || [app isKindOfClass:[NSNull class]]) {
                    continue;
                }
                NSString *bundle = IOSBInvokeNoArg(app, @"bundleIdentifier");
                if (![bundle isKindOfClass:[NSString class]] || bundle.length == 0) {
                    bundle = IOSBInvokeNoArg(app, @"displayIdentifier");
                }
                if ([bundle isKindOfClass:[NSString class]] && bundle.length > 0
                    && ![bundle isEqualToString:@"com.apple.springboard"]) {
                    if (gLoggedFrontmostBundles != nil && ![gLoggedFrontmostBundles containsObject:bundle]) {
                        [gLoggedFrontmostBundles addObject:bundle];
                        IORecorderLog(@"frontmost bundle resolved=%@ (SpringBoard capture)", bundle);
                    }
                    return bundle;
                }
            }
        }
    } @catch (NSException *exception) {
        IORecorderLog(@"frontmost bundle resolve failed: %@", exception.reason ?: @"?");
    }
    return nil;
}
// Swipe trajectory sampling: keep intermediate move points (normalized) so the
// exported swipe carries the real finger path, not just start/end.
// 0.4.3: use `coalescedTouchesForTouch:` so every touch sample the digitizer
// collected between UIKit frames is captured (typically 120Hz instead of the
// 60Hz display-rate delivery), lower the minimum step to ~1.5px and raise the
// cap so fast/long gestures are not truncated. Every sample also stores its
// relative timestamp in `path_t` (seconds from touch down) so the replay side
// can reproduce the real speed profile instead of uniform splits.
// 0.4.4: raise the cap 1024 -> 4096 points and enlarge the IPC message buffer
// accordingly; previously a >~9s swipe hit 1024 points (>64KB JSON) and was
// silently dropped by the IPC server, showing up as a fake pause in the export.
// 0.4.5: when the cap is reached, compact the stored samples (keep every other
// point, double the minimum step) and keep sampling, instead of stopping. A
// 53s stroke used to freeze at 4096 points (~39s) and collapse the remaining
// 14s into one straight chord with a single 14s path_t gap.
static const NSUInteger kIORecorderMaxPathPoints = 4096;
static const double kIORecorderInitialPathSampleDistance = 0.0015;
static const double kIORecorderMaxPathSampleDistance = 0.05;

static double IORecorderClamp01(double v) {
    if (v < 0.0) {
        return 0.0;
    }
    if (v > 1.0) {
        return 1.0;
    }
    return v;
}

// UITouch.timestamp is system uptime, which is shared by every process on the
// device but is not Unix epoch. Convert it with the current wall clock so
// events captured in different processes share one epoch-based timeline.
static NSTimeInterval IORecorderEpochForUptime(NSTimeInterval uptime) {
    NSTimeInterval nowEpoch = [[NSDate date] timeIntervalSince1970];
    NSTimeInterval nowUptime = [NSProcessInfo processInfo].systemUptime;
    NSTimeInterval epoch = nowEpoch - (nowUptime - uptime);
    return epoch > 0.0 ? epoch : nowEpoch;
}

static CGPoint IORecorderNormalizedPoint(UITouch *touch, CGSize windowSize) {
    // locationInView:nil returns the touch location in window coordinates.
    CGPoint loc = [touch locationInView:nil];
    return CGPointMake(IORecorderClamp01(loc.x / windowSize.width),
                       IORecorderClamp01(loc.y / windowSize.height));
}

static NSDictionary *IORecorderPointDictionary(CGPoint point) {
    double x = round(point.x * 1000000.0) / 1000000.0;
    double y = round(point.y * 1000000.0) / 1000000.0;
    return @{ @"x": @(x), @"y": @(y) };
}

static double IORecorderRoundTime(NSTimeInterval value) {
    return round(value * 1000000.0) / 1000000.0;
}

// Halves the stored trajectory (keeps index 0 = start, every other sample, and
// always the newest sample so the next step compares against the real tip) and
// doubles the minimum step. Times stay aligned because both arrays keep the
// same indices.
static void IORecorderCompactPathSamples(IORecorderTouchState *state) {
    NSUInteger count = state.pathSamples.count;
    if (count < 4) {
        return;
    }
    NSMutableArray<NSValue *> *points = [NSMutableArray arrayWithCapacity:count / 2 + 2];
    NSMutableArray<NSNumber *> *times = [NSMutableArray arrayWithCapacity:count / 2 + 2];
    for (NSUInteger i = 0; i < count; i += 2) {
        [points addObject:state.pathSamples[i]];
        [times addObject:i < state.pathTimes.count ? state.pathTimes[i] : @(0.0)];
    }
    if ((count - 1) % 2 != 0) {
        [points addObject:state.pathSamples.lastObject];
        [times addObject:state.pathTimes.count > 0 ? state.pathTimes.lastObject : @(0.0)];
    }
    state.pathSamples = points;
    state.pathTimes = times;
    state.lastPathSample = [points.lastObject CGPointValue];
    state.sampleStep = fmin(state.sampleStep * 2.0, kIORecorderMaxPathSampleDistance);
}

// Appends one sampled move point when it advances far enough; when the array
// is full the trajectory is compacted first so arbitrarily long gestures keep
// covering the whole duration at progressively coarser spacing.
static void IORecorderAppendPathSample(IORecorderTouchState *state, CGPoint point, NSTimeInterval relativeTime) {
    if (state.pathSamples.count >= kIORecorderMaxPathPoints - 1) {
        IORecorderCompactPathSamples(state);
        if (state.pathSamples.count >= kIORecorderMaxPathPoints - 1) {
            return;
        }
    }
    double step = hypot(point.x - state.lastPathSample.x, point.y - state.lastPathSample.y);
    if (step < state.sampleStep) {
        return;
    }
    if (relativeTime < 0.0) {
        relativeTime = 0.0;
    }
    [state.pathSamples addObject:[NSValue valueWithCGPoint:point]];
    [state.pathTimes addObject:@(IORecorderRoundTime(relativeTime))];
    state.lastPathSample = point;
}

static void IORecorderProcessTouches(NSSet<UITouch *> *touches, UIEvent *event) {
    for (UITouch *touch in touches) {
        NSValue *key = [NSValue valueWithPointer:(__bridge const void *)touch];
        UITouchPhase phase = touch.phase;

        if (phase == UITouchPhaseBegan) {
            UIWindow *window = touch.window;
            CGSize size = window ? window.bounds.size : CGSizeZero;
            if (size.width <= 0.0 || size.height <= 0.0) {
                continue;
            }
            gTouchSequence += 1;
            IORecorderTouchState *state = [[IORecorderTouchState alloc] init];
            state.startTimestamp = touch.timestamp;
            state.startEpoch = IORecorderEpochForUptime(touch.timestamp);
            state.windowSize = size;
            state.startNormalized = IORecorderNormalizedPoint(touch, size);
            state.maxDisplacement = 0.0;
            state.touchSequence = gTouchSequence;
            state.pathSamples = [NSMutableArray arrayWithObject:[NSValue valueWithCGPoint:state.startNormalized]];
            state.pathTimes = [NSMutableArray arrayWithObject:@(0.0)];
            state.lastPathSample = state.startNormalized;
            state.sampleStep = kIORecorderInitialPathSampleDistance;
            gTouchStates[key] = state;
            IORecorderIPCDispatchActivity([NSString stringWithFormat:@"touch-%d-%llu", getpid(), state.touchSequence], @"begin");
            continue;
        }

        IORecorderTouchState *state = gTouchStates[key];
        if (state == nil) {
            continue;
        }

        if (phase == UITouchPhaseMoved) {
            // UIKit coalesces touch events to the display refresh rate. The
            // event still carries every intermediate sample the digitizer
            // produced; replay them in order so fast finger movement keeps its
            // real point density and timestamps.
            NSArray<UITouch *> *coalesced = nil;
            if (event != nil) {
                coalesced = [event coalescedTouchesForTouch:touch];
            }
            NSTimeInterval lastProcessed = -1.0;
            if (coalesced.count > 0) {
                for (UITouch *sample in coalesced) {
                    CGPoint p = IORecorderNormalizedPoint(sample, state.windowSize);
                    double d = hypot(p.x - state.startNormalized.x, p.y - state.startNormalized.y);
                    if (d > state.maxDisplacement) {
                        state.maxDisplacement = d;
                    }
                    IORecorderAppendPathSample(state, p, sample.timestamp - state.startTimestamp);
                    lastProcessed = sample.timestamp;
                }
            }
            if (coalesced.count == 0 || touch.timestamp > lastProcessed + 1.0e-6) {
                CGPoint p = IORecorderNormalizedPoint(touch, state.windowSize);
                double d = hypot(p.x - state.startNormalized.x, p.y - state.startNormalized.y);
                if (d > state.maxDisplacement) {
                    state.maxDisplacement = d;
                }
                IORecorderAppendPathSample(state, p, touch.timestamp - state.startTimestamp);
            }
            continue;
        }

        if (phase == UITouchPhaseEnded) {
            [gTouchStates removeObjectForKey:key];
            CGPoint endPoint = IORecorderNormalizedPoint(touch, state.windowSize);
            double dx = endPoint.x - state.startNormalized.x;
            double dy = endPoint.y - state.startNormalized.y;
            double displacement = hypot(dx, dy);
            if (displacement < state.maxDisplacement) {
                displacement = state.maxDisplacement;
            }
            NSTimeInterval duration = touch.timestamp - state.startTimestamp;
            if (duration < 0.0) {
                duration = 0.0;
            }
            NSTimeInterval roundedDuration = IORecorderRoundTime(duration);
            NSString *type = [EventClassifier classifyWithDuration:duration displacement:displacement];

            unsigned long long seq = state.touchSequence;
            NSString *touchID = [NSString stringWithFormat:@"touch-%d-%llu", getpid(), seq];
            NSString *eventID = [NSString stringWithFormat:@"evt-%d-%llu-%@", getpid(), seq, [[NSUUID UUID] UUIDString]];

            NSMutableDictionary *action = [NSMutableDictionary dictionary];
            action[@"type"] = type;
            action[@"timestamp"] = @(state.startEpoch);
            action[@"bundle_id"] = gCaptureBundleID ?: @"unknown";
            action[@"process_id"] = @(getpid());
            action[@"event_id"] = eventID;
            action[@"touch_id"] = touchID;
            if ([gCaptureBundleID isEqualToString:@"com.apple.springboard"]) {
                NSString *frontmostBundle = IORecorderFrontmostAppBundleID();
                if (frontmostBundle.length > 0) {
                    action[@"resolved_bundle_id"] = frontmostBundle;
                }
            }
            if ([type isEqualToString:IORecorderActionSwipe]) {
                NSMutableArray *path = [NSMutableArray arrayWithCapacity:state.pathSamples.count + 1];
                NSMutableArray *times = [NSMutableArray arrayWithCapacity:state.pathTimes.count + 1];
                [path addObject:IORecorderPointDictionary(state.startNormalized)];
                [times addObject:@(0.0)];
                for (NSUInteger i = 1; i < state.pathSamples.count; i++) {
                    [path addObject:IORecorderPointDictionary([state.pathSamples[i] CGPointValue])];
                    NSNumber *sampleTime = i < state.pathTimes.count ? state.pathTimes[i] : @(roundedDuration);
                    [times addObject:sampleTime];
                }
                if (hypot(state.lastPathSample.x - endPoint.x, state.lastPathSample.y - endPoint.y) <= 1e-6) {
                    path[path.count - 1] = IORecorderPointDictionary(endPoint);
                    times[times.count - 1] = @(roundedDuration);
                } else {
                    [path addObject:IORecorderPointDictionary(endPoint)];
                    [times addObject:@(roundedDuration)];
                }
                while (path.count > kIORecorderMaxPathPoints) {
                    [path removeObjectAtIndex:path.count - 2];
                    [times removeObjectAtIndex:times.count - 2];
                }
                // Keep the relative timeline monotonic and bounded by duration.
                double previousTime = 0.0;
                for (NSUInteger i = 0; i < times.count; i++) {
                    double value = [times[i] doubleValue];
                    if (value < previousTime) {
                        value = previousTime;
                    }
                    if (value > roundedDuration) {
                        value = roundedDuration;
                    }
                    times[i] = @(IORecorderRoundTime(value));
                    previousTime = value;
                }
                action[@"start"] = IORecorderPointDictionary(state.startNormalized);
                action[@"end"] = IORecorderPointDictionary(endPoint);
                action[@"path"] = path;
                action[@"path_t"] = times;
                action[@"duration"] = @(roundedDuration);
            } else if ([type isEqualToString:IORecorderActionLongPress]) {
                action[@"x"] = @(state.startNormalized.x);
                action[@"y"] = @(state.startNormalized.y);
                action[@"duration"] = @(roundedDuration);
            } else {
                action[@"x"] = @(state.startNormalized.x);
                action[@"y"] = @(state.startNormalized.y);
                // Record the real tap hold time (~0.05-0.2s) so replay does not
                // have to guess a fixed click duration.
                action[@"duration"] = @(roundedDuration);
            }

            IORecorderLog(@"touch captured type=%@ bundle=%@ pid=%d dur=%.3f disp=%.4f event=%@",
                          type, gCaptureBundleID, getpid(), duration, displacement, eventID);
            IORecorderIPCDispatchAction(action);
            IORecorderIPCDispatchActivity(touchID, @"end");
            continue;
        }

        if (phase == UITouchPhaseCancelled) {
            [gTouchStates removeObjectForKey:key];
            IORecorderIPCDispatchActivity([NSString stringWithFormat:@"touch-%d-%llu", getpid(), state.touchSequence], @"end");
            IORecorderLog(@"touch cancelled bundle=%@ pid=%d", gCaptureBundleID, getpid());
        }
    }
}

static void IORecorderSwizzledSendEvent(id self, SEL _cmd, UIEvent *event) {
    @autoreleasepool {
        if (IORecorderIsRecordingActive()) {
            NSSet<UITouch *> *touches = [event allTouches];
            if (touches.count > 0) {
                IORecorderProcessTouches(touches, event);
            }
        } else if (gTouchStates.count > 0) {
            [gTouchStates removeAllObjects];
        }
    }
    ((void (*)(id, SEL, UIEvent *))gOriginalSendEvent)(self, _cmd, event);
}

void IORecorderTouchCaptureInstall(void) {
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        gTouchStates = [NSMutableDictionary dictionary];
        gLoggedFrontmostBundles = [NSMutableSet set];
        gCaptureBundleID = IORecorderBundleIdentifier();
        Method method = class_getInstanceMethod([UIApplication class], @selector(sendEvent:));
        if (method == NULL) {
            IORecorderLog(@"touch capture install failed: UIApplication sendEvent: not found");
            return;
        }
        gOriginalSendEvent = method_setImplementation(method, (IMP)IORecorderSwizzledSendEvent);
        IORecorderLog(@"touch capture installed bundle=%@ pid=%d", gCaptureBundleID, getpid());

        // 1s activity heartbeat while any touch is down on the main thread, so
        // stationary long presses (>30s) are never treated as idle by the core.
        dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
        dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 1 * NSEC_PER_SEC), 1 * NSEC_PER_SEC, 100 * NSEC_PER_MSEC);
        dispatch_source_set_event_handler(timer, ^{
            if (!IORecorderIsRecordingActive() || gTouchStates.count == 0) {
                return;
            }
            for (NSValue *key in [gTouchStates allKeys]) {
                IORecorderTouchState *state = gTouchStates[key];
                if (state != nil) {
                    IORecorderIPCDispatchActivity([NSString stringWithFormat:@"touch-%d-%llu", getpid(), state.touchSequence], @"ping");
                }
            }
        });
        dispatch_resume(timer);
    });
}
