#import "RecorderCore.h"
#import "EventClassifier.h"
#import "JSONExporter.h"
#import "ControlChannel.h"
#import "Logger.h"
#import <dispatch/dispatch.h>
#import <math.h>
#import <unistd.h>

NSString * const IORecorderErrorDomain = @"com.hexy.iosrecorder";
static const NSUInteger kIORecorderMaxActions = 50000;
static const double kIORecorderDefaultIdleTimeout = 30.0;
static const double kIORecorderDefaultMaxDuration = 3600.0;
static const double kIORecorderActiveTouchStale = 3.5;

NSString *IORecorderErrorCodeString(IORecorderErrorCode code) {
    switch (code) {
        case IORecorderErrorAlreadyRecording:
            return @"already_recording";
        case IORecorderErrorNotRecording:
            return @"not_recording";
        case IORecorderErrorNoSession:
            return @"no_session";
        case IORecorderErrorInvalidScope:
            return @"invalid_scope";
        case IORecorderErrorInvalidEvents:
            return @"invalid_events";
        case IORecorderErrorInvalidPauseThreshold:
            return @"invalid_pause_threshold";
        case IORecorderErrorInvalidIdleTimeout:
            return @"invalid_idle_timeout";
        case IORecorderErrorInvalidMaxDuration:
            return @"invalid_max_duration";
        case IORecorderErrorInvalidMaxActions:
            return @"invalid_max_actions";
        case IORecorderErrorNoClientConnected:
            return @"no_client_connected";
        case IORecorderErrorClientNotAuthorized:
            return @"client_not_authorized";
    }
    return @"internal_error";
}

static NSString *RecordingStatePath(void) {
    return [IORecorderDataDirectory() stringByAppendingPathComponent:@"recording.state"];
}

BOOL IORecorderIsRecordingActive(void) {
    return access(RecordingStatePath().fileSystemRepresentation, F_OK) == 0;
}

void IORecorderResetRecordingState(void) {
    unlink(RecordingStatePath().fileSystemRepresentation);
}

static NSError *MakeCoreError(IORecorderErrorCode code, NSString *message) {
    return [NSError errorWithDomain:IORecorderErrorDomain
                               code:code
                           userInfo:@{
                               NSLocalizedDescriptionKey: message,
                               @"code": IORecorderErrorCodeString(code),
                           }];
}

@interface IORecorderCore () {
    NSLock *_lock;
    NSString *_sessionID;
    NSString *_scope;
    NSArray<NSString *> *_events;
    NSMutableArray *_actions;
    NSMutableSet<NSString *> *_eventIDs;
    BOOL _recording;
    NSUInteger _sessionCounter;
    double _pauseThreshold;
    double _idleTimeout;
    double _maxDuration;
    NSUInteger _maxActions;
    double _sessionStartUptime;
    double _lastActivityUptime;
    BOOL _hasFirstAction;
    NSString *_stopReason;
    BOOL _discarded;
    NSMutableDictionary<NSString *, NSNumber *> *_activeTouches;
    dispatch_source_t _guardTimer;
    dispatch_queue_t _timerQueue;
}
@end

@implementation IORecorderCore

+ (instancetype)sharedCore {
    static IORecorderCore *core = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        core = [[IORecorderCore alloc] init];
    });
    return core;
}

- (instancetype)init {
    self = [super init];
    if (self) {
        _lock = [[NSLock alloc] init];
        _actions = [NSMutableArray array];
        _eventIDs = [NSMutableSet set];
        _recording = NO;
        _sessionCounter = 0;
        _pauseThreshold = 0.0;
        _idleTimeout = kIORecorderDefaultIdleTimeout;
        _maxDuration = kIORecorderDefaultMaxDuration;
        _maxActions = kIORecorderMaxActions;
        _activeTouches = [NSMutableDictionary dictionary];
        _timerQueue = dispatch_queue_create("com.hexy.iosrecorder.guard", DISPATCH_QUEUE_SERIAL);
    }
    return self;
}

static double IORecorderNowUptime(void) {
    return [NSProcessInfo processInfo].systemUptime;
}

static NSSet *AllowedEvents(void) {
    return [NSSet setWithObjects:IORecorderActionClick, IORecorderActionSwipe, IORecorderActionLongPress, nil];
}

static BOOL IsNormalizedNumber(id value) {
    if (![value isKindOfClass:[NSNumber class]]) {
        return NO;
    }
    double d = [(NSNumber *)value doubleValue];
    return d >= 0.0 && d <= 1.0;
}

static BOOL IsNonNegativeNumber(id value) {
    if (![value isKindOfClass:[NSNumber class]]) {
        return NO;
    }
    double d = [(NSNumber *)value doubleValue];
    return d >= 0.0 && d < 1.0e12;
}

static BOOL IsPoint(id value) {
    return [value isKindOfClass:[NSDictionary class]]
        && IsNormalizedNumber(((NSDictionary *)value)[@"x"])
        && IsNormalizedNumber(((NSDictionary *)value)[@"y"]);
}

static BOOL IsSpringBoardBundle(id bundleID) {
    return [bundleID isKindOfClass:[NSString class]] && [(NSString *)bundleID isEqualToString:@"com.apple.springboard"];
}

static BOOL PointsMatch(NSDictionary *a, NSDictionary *b) {
    double ax = [a[@"x"] doubleValue];
    double ay = [a[@"y"] doubleValue];
    double bx = [b[@"x"] doubleValue];
    double by = [b[@"y"] doubleValue];
    return fabs(ax - bx) <= 1e-3 && fabs(ay - by) <= 1e-3;
}

// SpringBoard receives every touch in addition to the foreground app, so each
// physical gesture can arrive twice with identical geometry and near-identical
// timestamps. Treat those as the same touch.
static BOOL ActionsRepresentSameTouch(NSDictionary *a, NSDictionary *b) {
    if (![a[@"type"] isEqual:b[@"type"]]) {
        return NO;
    }
    if (fabs([a[@"timestamp"] doubleValue] - [b[@"timestamp"] doubleValue]) > 0.05) {
        return NO;
    }
    if ([a[@"type"] isEqualToString:IORecorderActionSwipe]) {
        if (!PointsMatch(a[@"start"], b[@"start"]) || !PointsMatch(a[@"end"], b[@"end"])) {
            return NO;
        }
    } else if (!PointsMatch(@{ @"x": a[@"x"] ?: @0, @"y": a[@"y"] ?: @0 },
                            @{ @"x": b[@"x"] ?: @0, @"y": b[@"y"] ?: @0 })) {
        return NO;
    }
    if (a[@"duration"] && b[@"duration"]) {
        if (fabs([a[@"duration"] doubleValue] - [b[@"duration"] doubleValue]) > 0.05) {
            return NO;
        }
    }
    return YES;
}

static BOOL ValidateActionPayload(NSDictionary *action) {
    NSString *type = action[@"type"];
    if (![type isKindOfClass:[NSString class]]) {
        return NO;
    }
    if (!IsNonNegativeNumber(action[@"timestamp"])) {
        return NO;
    }
    if (![action[@"bundle_id"] isKindOfClass:[NSString class]] || [action[@"bundle_id"] length] == 0) {
        return NO;
    }
    NSNumber *pid = action[@"process_id"];
    if (![pid isKindOfClass:[NSNumber class]] || pid.intValue <= 0) {
        return NO;
    }
    if ([type isEqualToString:IORecorderActionClick]) {
        if (!(IsNormalizedNumber(action[@"x"]) && IsNormalizedNumber(action[@"y"]))) {
            return NO;
        }
        id clickDuration = action[@"duration"];
        if (clickDuration != nil && !IsNonNegativeNumber(clickDuration)) {
            return NO;
        }
        return YES;
    }
    if ([type isEqualToString:IORecorderActionSwipe]) {
        if (!IsPoint(action[@"start"]) || !IsPoint(action[@"end"]) || !IsNonNegativeNumber(action[@"duration"])) {
            return NO;
        }
        id path = action[@"path"];
        if (path != nil) {
            if (![path isKindOfClass:[NSArray class]]) {
                return NO;
            }
            NSArray *points = (NSArray *)path;
            if (points.count < 2 || points.count > 4096) {
                return NO;
            }
            for (id point in points) {
                if (!IsPoint(point)) {
                    return NO;
                }
            }
            id pathTimes = action[@"path_t"];
            if (pathTimes != nil) {
                if (![pathTimes isKindOfClass:[NSArray class]]) {
                    return NO;
                }
                NSArray *times = (NSArray *)pathTimes;
                if (times.count != points.count) {
                    return NO;
                }
                double total = [action[@"duration"] doubleValue];
                double previous = -1.0;
                for (id value in times) {
                    if (!IsNonNegativeNumber(value)) {
                        return NO;
                    }
                    double current = [(NSNumber *)value doubleValue];
                    if (current + 1.0e-6 < previous) {
                        return NO;
                    }
                    if (current > total + 0.05) {
                        return NO;
                    }
                    previous = current;
                }
            }
        } else if (action[@"path_t"] != nil) {
            return NO;
        }
        return YES;
    }
    if ([type isEqualToString:IORecorderActionLongPress]) {
        return IsNormalizedNumber(action[@"x"]) && IsNormalizedNumber(action[@"y"]) && IsNonNegativeNumber(action[@"duration"]);
    }
    return NO;
}

static const double kIORecorderMaxPauseThreshold = 3600.0;
static NSString * const IORecorderActionPause = @"pause";

static double ActionDuration(NSDictionary *action) {
    id value = action[@"duration"];
    return [value isKindOfClass:[NSNumber class]] ? [(NSNumber *)value doubleValue] : 0.0;
}

static NSArray *SortedActionsByTimestamp(NSArray *actions) {
    return [actions sortedArrayUsingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
        double ta = [a[@"timestamp"] doubleValue];
        double tb = [b[@"timestamp"] doubleValue];
        if (ta < tb) {
            return NSOrderedAscending;
        }
        if (ta > tb) {
            return NSOrderedDescending;
        }
        return [(NSString *)a[@"event_id"] compare:(NSString *)b[@"event_id"]];
    }];
}

// Inserts a synthetic `pause` action between two consecutive touches whose idle
// gap (next timestamp - previous end) is >= threshold. Pauses are derived from
// the sorted touch list at export/status time so they automatically follow
// de-duplication (a SpringBoard copy replaced by the foreground app copy).
static NSArray *ExpandedActionsWithPauses(NSArray *sortedActions, double threshold) {
    if (threshold <= 0.0 || sortedActions.count < 2) {
        return sortedActions;
    }
    NSMutableArray *out = [NSMutableArray arrayWithCapacity:sortedActions.count * 2];
    for (NSUInteger i = 0; i < sortedActions.count; i++) {
        NSDictionary *current = sortedActions[i];
        [out addObject:current];
        if (i + 1 >= sortedActions.count) {
            break;
        }
        NSDictionary *next = sortedActions[i + 1];
        double end = [current[@"timestamp"] doubleValue] + ActionDuration(current);
        double gap = [next[@"timestamp"] doubleValue] - end;
        if (gap + 1.0e-9 < threshold || gap <= 0.0) {
            continue;
        }
        NSString *previousID = [current[@"event_id"] isKindOfClass:[NSString class]] ? current[@"event_id"] : nil;
        NSString *resolvedBundle = current[@"resolved_bundle_id"];
        NSString *bundle = [resolvedBundle isKindOfClass:[NSString class]] && [resolvedBundle length] > 0
            ? resolvedBundle
            : ([current[@"bundle_id"] isKindOfClass:[NSString class]] ? current[@"bundle_id"] : @"com.apple.springboard");
        NSMutableDictionary *pause = [NSMutableDictionary dictionary];
        pause[@"type"] = IORecorderActionPause;
        pause[@"timestamp"] = @(end);
        pause[@"duration"] = @(gap);
        pause[@"bundle_id"] = bundle;
        if (previousID.length > 0) {
            pause[@"event_id"] = [@"pause-" stringByAppendingString:previousID];
            pause[@"after_event_id"] = previousID;
        } else {
            pause[@"event_id"] = [NSString stringWithFormat:@"pause-%lu-%@", (unsigned long)i, [[NSUUID UUID] UUIDString]];
        }
        [out addObject:pause];
    }
    return out;
}

// Strips the internal resolved_bundle_id hint from exported actions and applies
// it to bundle_id. Kept separate from stored bundle_id so SpringBoard dedupe still
// recognizes SpringBoard copies until a foreground app copy replaces them.
static NSArray *MaterializeActionsForExport(NSArray *actions) {
    NSMutableArray *out = [NSMutableArray arrayWithCapacity:actions.count];
    for (NSDictionary *action in actions) {
        NSMutableDictionary *copy = [action mutableCopy];
        id resolvedBundle = copy[@"resolved_bundle_id"];
        [copy removeObjectForKey:@"resolved_bundle_id"];
        if ([resolvedBundle isKindOfClass:[NSString class]] && [resolvedBundle length] > 0) {
            copy[@"bundle_id"] = resolvedBundle;
        }
        [out addObject:copy];
    }
    return out;
}

- (void)stopGuardTimerLocked {
    if (_guardTimer != nil) {
        dispatch_source_cancel(_guardTimer);
        _guardTimer = nil;
    }
}

- (void)startGuardTimerLocked {
    [self stopGuardTimerLocked];
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, _timerQueue);
    if (timer == nil) {
        return;
    }
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 250 * NSEC_PER_MSEC),
                              250 * NSEC_PER_MSEC, 50 * NSEC_PER_MSEC);
    __weak IORecorderCore *weakSelf = self;
    dispatch_source_set_event_handler(timer, ^{
        [weakSelf guardTick];
    });
    _guardTimer = timer;
    dispatch_resume(timer);
}

- (NSDictionary *)stopLockedWithReason:(NSString *)reason {
    _recording = NO;
    IORecorderResetRecordingState();
    [self stopGuardTimerLocked];
    [_activeTouches removeAllObjects];
    _stopReason = [reason copy];
    NSArray *stoppedActions = ExpandedActionsWithPauses(SortedActionsByTimestamp(_actions), _pauseThreshold);
    return @{
        @"session_id": _sessionID ?: [NSNull null],
        @"status": @"stopped",
        @"action_count": @(stoppedActions.count),
        @"stop_reason": _stopReason ?: @"manual_stop",
    };
}

- (void)pushStateEvent {
    IORecorderControlPushEvent(@{ @"event": @"state", @"status": [self status] ?: @{} });
}

- (void)guardTick {
    BOOL stopped = NO;
    NSString *reason = nil;
    [_lock lock];
    if (!_recording) {
        [_lock unlock];
        return;
    }
    double now = IORecorderNowUptime();
    for (NSString *key in [_activeTouches allKeys]) {
        if (now - [_activeTouches[key] doubleValue] > kIORecorderActiveTouchStale) {
            [_activeTouches removeObjectForKey:key];
        }
    }
    if (_maxDuration > 0.0 && now - _sessionStartUptime >= _maxDuration) {
        reason = @"max_duration";
    } else if (_idleTimeout > 0.0 && _hasFirstAction && _activeTouches.count == 0
               && now - _lastActivityUptime >= _idleTimeout) {
        reason = @"idle_timeout";
    }
    if (reason != nil) {
        [self stopLockedWithReason:reason];
        stopped = YES;
    }
    [_lock unlock];
    if (stopped) {
        IORecorderLog(@"recording auto-stopped reason=%@ idle=%.2f max_duration=%.0f", reason, _idleTimeout, _maxDuration);
        [self pushStateEvent];
    }
}

static BOOL IORecorderParseTimeout(id value, double fallback, double maxAllowed, double *outValue) {
    if (value == nil || value == [NSNull null]) {
        *outValue = fallback;
        return YES;
    }
    if (![value isKindOfClass:[NSNumber class]]) {
        return NO;
    }
    double number = [(NSNumber *)value doubleValue];
    if (!isfinite(number) || number < 0.0 || number > maxAllowed) {
        return NO;
    }
    if (number > 0.0 && number < 1.0) {
        return NO;
    }
    *outValue = number;
    return YES;
}

- (NSDictionary *)startRecordingWithOptions:(NSDictionary *)options error:(NSError **)error {
    if (![options isKindOfClass:[NSDictionary class]]) {
        if (error) {
            *error = MakeCoreError(IORecorderErrorInvalidScope, @"options must be an object");
        }
        return nil;
    }
    NSString *clientID = options[@"client_id"];
    if (![clientID isKindOfClass:[NSString class]] || clientID.length == 0) {
        if (error) {
            *error = MakeCoreError(IORecorderErrorNoClientConnected,
                                   @"no control client connected; recording is disabled without a connected console");
        }
        return nil;
    }
    if (!IORecorderControlIsClientAuthorized(clientID)) {
        if (error) {
            BOOL any = IORecorderControlCurrentClientID().length > 0;
            *error = MakeCoreError(any ? IORecorderErrorClientNotAuthorized : IORecorderErrorNoClientConnected,
                                   any ? @"client_id does not match the connected control client"
                                       : @"no control client connected; recording is disabled without a connected console");
        }
        return nil;
    }

    [_lock lock];
    if (_recording) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorAlreadyRecording, @"a recording session is already active");
        }
        return nil;
    }
    id scope = options[@"scope"];
    id events = options[@"events"];
    id pauseThreshold = options[@"pause_threshold"];
    if (![scope isKindOfClass:[NSString class]] || ![(NSString *)scope isEqualToString:@"all"]) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorInvalidScope, @"scope must be \"all\"");
        }
        return nil;
    }
    if (![events isKindOfClass:[NSArray class]] || [(NSArray *)events count] == 0) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorInvalidEvents, @"events must be a non-empty array");
        }
        return nil;
    }
    NSSet *allowed = AllowedEvents();
    NSMutableArray<NSString *> *validated = [NSMutableArray array];
    for (id item in (NSArray *)events) {
        if (![item isKindOfClass:[NSString class]] || ![allowed containsObject:item]) {
            [_lock unlock];
            if (error) {
                *error = MakeCoreError(IORecorderErrorInvalidEvents, @"events may only contain click, swipe and long_press");
            }
            return nil;
        }
        if (![validated containsObject:item]) {
            [validated addObject:item];
        }
    }

    double threshold = 0.0;
    if (pauseThreshold != nil && pauseThreshold != [NSNull null]) {
        if (![pauseThreshold isKindOfClass:[NSNumber class]]) {
            [_lock unlock];
            if (error) {
                *error = MakeCoreError(IORecorderErrorInvalidPauseThreshold, @"pause_threshold must be a number between 0 and 3600 seconds");
            }
            return nil;
        }
        threshold = [(NSNumber *)pauseThreshold doubleValue];
        if (!isfinite(threshold) || threshold < 0.0 || threshold > kIORecorderMaxPauseThreshold) {
            [_lock unlock];
            if (error) {
                *error = MakeCoreError(IORecorderErrorInvalidPauseThreshold, @"pause_threshold must be a number between 0 and 3600 seconds");
            }
            return nil;
        }
    }

    double idleTimeout = kIORecorderDefaultIdleTimeout;
    if (!IORecorderParseTimeout(options[@"idle_timeout_s"], kIORecorderDefaultIdleTimeout, 3600.0, &idleTimeout)) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorInvalidIdleTimeout, @"idle_timeout_s must be 0 (disabled) or 1..3600 seconds");
        }
        return nil;
    }
    double maxDuration = kIORecorderDefaultMaxDuration;
    if (!IORecorderParseTimeout(options[@"max_duration_s"], kIORecorderDefaultMaxDuration, 86400.0, &maxDuration)) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorInvalidMaxDuration, @"max_duration_s must be 0 (disabled) or 1..86400 seconds");
        }
        return nil;
    }
    NSUInteger maxActions = kIORecorderMaxActions;
    id maxActionsValue = options[@"max_actions"];
    if (maxActionsValue != nil && maxActionsValue != [NSNull null]) {
        if (![maxActionsValue isKindOfClass:[NSNumber class]]) {
            [_lock unlock];
            if (error) {
                *error = MakeCoreError(IORecorderErrorInvalidMaxActions, @"max_actions must be 100..50000 (0 = system default)");
            }
            return nil;
        }
        double raw = [(NSNumber *)maxActionsValue doubleValue];
        if (!isfinite(raw) || raw < 0.0 || raw > (double)kIORecorderMaxActions || (raw > 0.0 && raw < 100.0)) {
            [_lock unlock];
            if (error) {
                *error = MakeCoreError(IORecorderErrorInvalidMaxActions, @"max_actions must be 100..50000 (0 = system default)");
            }
            return nil;
        }
        maxActions = raw == 0.0 ? kIORecorderMaxActions : (NSUInteger)llround(raw);
    }

    _sessionCounter += 1;
    static NSDateFormatter *stampFormatter = nil;
    static dispatch_once_t stampOnce;
    dispatch_once(&stampOnce, ^{
        stampFormatter = [[NSDateFormatter alloc] init];
        stampFormatter.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
        stampFormatter.dateFormat = @"yyyyMMdd-HHmmss-SSS";
    });
    NSString *stamp = [stampFormatter stringFromDate:[NSDate date]];
    _sessionID = [NSString stringWithFormat:@"session-%@-%03lu", stamp, (unsigned long)_sessionCounter];
    _scope = @"all";
    _events = [validated copy];
    _pauseThreshold = threshold;
    _idleTimeout = idleTimeout;
    _maxDuration = maxDuration;
    _maxActions = maxActions;
    _sessionStartUptime = IORecorderNowUptime();
    _lastActivityUptime = _sessionStartUptime;
    _hasFirstAction = NO;
    _stopReason = nil;
    _discarded = NO;
    [_actions removeAllObjects];
    [_eventIDs removeAllObjects];
    [_activeTouches removeAllObjects];
    _recording = YES;
    [[_sessionID dataUsingEncoding:NSUTF8StringEncoding] writeToFile:RecordingStatePath() atomically:YES];
    [self startGuardTimerLocked];

    NSDictionary *result = @{
        @"session_id": _sessionID,
        @"status": @"recording",
        @"scope": _scope,
        @"events": _events,
        @"pause_threshold": @(_pauseThreshold),
        @"idle_timeout_s": @(_idleTimeout),
        @"max_duration_s": @(_maxDuration),
        @"max_actions": @(_maxActions),
        @"client_id": clientID,
    };
    [_lock unlock];
    IORecorderLog(@"recording started session=%@ client=%@ idle=%.2f max_duration=%.0f max_actions=%lu",
                  result[@"session_id"], clientID, idleTimeout, maxDuration, (unsigned long)maxActions);
    [self pushStateEvent];
    return result;
}

- (NSDictionary *)stopRecordingWithError:(NSError **)error {
    [_lock lock];
    if (!_recording) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorNotRecording, @"no active recording session");
        }
        return nil;
    }
    NSDictionary *result = [self stopLockedWithReason:@"manual_stop"];
    [_lock unlock];
    IORecorderLog(@"recording stopped session=%@ actions=%@", result[@"session_id"], result[@"action_count"]);
    [self pushStateEvent];
    return result;
}

- (BOOL)isRecordingSession {
    [_lock lock];
    BOOL recording = _recording;
    [_lock unlock];
    return recording;
}

- (void)handleActivity:(NSString *)touchID state:(NSString *)state {
    if (![touchID isKindOfClass:[NSString class]] || touchID.length == 0) {
        return;
    }
    [_lock lock];
    if (_recording) {
        double now = IORecorderNowUptime();
        _lastActivityUptime = now;
        if ([state isEqualToString:@"end"]) {
            [_activeTouches removeObjectForKey:touchID];
        } else {
            _activeTouches[touchID] = @(now);
        }
    }
    [_lock unlock];
}

- (void)discardRecordingWithReason:(NSString *)reason {
    [self discardRecordingWithReason:reason source:nil];
}

- (void)discardRecordingWithReason:(NSString *)reason source:(NSString *)source {
    BOOL changed = NO;
    NSUInteger discardedActions = 0;
    NSString *discardedSession = nil;
    [_lock lock];
    if (_recording) {
        discardedActions = _actions.count;
        discardedSession = [_sessionID copy];
        _recording = NO;
        IORecorderResetRecordingState();
        [self stopGuardTimerLocked];
        [_actions removeAllObjects];
        [_eventIDs removeAllObjects];
        [_activeTouches removeAllObjects];
        _sessionID = nil;
        _stopReason = [reason copy];
        _discarded = YES;
        changed = YES;
    }
    [_lock unlock];
    if (changed) {
        if (source.length > 0) {
            IORecorderLog(@"recording discarded reason=%@ actions=%lu session=%@ source=%@",
                          reason ?: @"unknown", (unsigned long)discardedActions,
                          discardedSession ?: @"-", source);
        } else {
            IORecorderLog(@"recording discarded reason=%@ actions=%lu session=%@",
                          reason ?: @"unknown", (unsigned long)discardedActions,
                          discardedSession ?: @"-");
        }
        IORecorderControlPushEvent(@{ @"event": @"discarded", @"reason": reason ?: @"unknown", @"status": [self status] ?: @{} });
    }
}

- (void)handleDeviceSleepWithSource:(NSString *)source {
    [self discardRecordingWithReason:@"device_sleep" source:source];
}

- (void)handleDeviceSleep {
    [self discardRecordingWithReason:@"device_sleep"];
}

- (BOOL)ingestAction:(NSDictionary *)action {
    if (![action isKindOfClass:[NSDictionary class]] || !ValidateActionPayload(action)) {
        return NO;
    }
    [_lock lock];
    if (!_recording || _actions.count >= kIORecorderMaxActions) {
        [_lock unlock];
        return NO;
    }
    NSString *type = action[@"type"];
    if (![_events containsObject:type]) {
        [_lock unlock];
        return NO;
    }
    NSMutableDictionary *stored = [action mutableCopy];
    NSString *eventID = stored[@"event_id"];
    if (![eventID isKindOfClass:[NSString class]] || eventID.length == 0) {
        eventID = [NSString stringWithFormat:@"evt-%d-%@", getpid(), [[NSUUID UUID] UUIDString]];
        stored[@"event_id"] = eventID;
    }
    if ([_eventIDs containsObject:eventID]) {
        [_lock unlock];
        return NO;
    }

    BOOL storedIsSpringBoard = IsSpringBoardBundle(stored[@"bundle_id"]);
    for (NSUInteger i = 0; i < _actions.count; i++) {
        NSDictionary *existing = _actions[i];
        if (!ActionsRepresentSameTouch(existing, stored)) {
            continue;
        }
        if (IsSpringBoardBundle(existing[@"bundle_id"]) && !storedIsSpringBoard) {
            // Prefer the foreground app's copy over SpringBoard's duplicate.
            [_eventIDs removeObject:existing[@"event_id"]];
            [_eventIDs addObject:eventID];
            _actions[i] = [stored copy];
            [_lock unlock];
            return YES;
        }
        [_lock unlock];
        return NO;
    }

    [_eventIDs addObject:eventID];
    [_actions addObject:[stored copy]];
    _hasFirstAction = YES;
    _lastActivityUptime = IORecorderNowUptime();
    BOOL hitActionLimit = (_actions.count >= _maxActions);
    if (hitActionLimit) {
        [self stopLockedWithReason:@"max_actions"];
    }
    [_lock unlock];
    if (hitActionLimit) {
        IORecorderLog(@"recording auto-stopped reason=max_actions limit=%lu", (unsigned long)_maxActions);
        [self pushStateEvent];
    }
    return YES;
}

- (NSDictionary *)status {
    [_lock lock];
    NSUInteger activeCount = _activeTouches.count;
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    result[@"recording"] = @(_recording);
    result[@"session_id"] = _sessionID ?: [NSNull null];
    result[@"scope"] = _scope ?: [NSNull null];
    result[@"events"] = _events ?: @[];
    result[@"pause_threshold"] = @(_pauseThreshold);
    result[@"idle_timeout_s"] = @(_idleTimeout);
    result[@"max_duration_s"] = @(_maxDuration);
    result[@"max_actions"] = @(_maxActions);
    result[@"stop_reason"] = _stopReason ?: [NSNull null];
    result[@"discarded"] = @(_discarded);
    result[@"has_first_action"] = @(_hasFirstAction);
    result[@"active_touches"] = @(activeCount);
    if (_recording) {
        double now = IORecorderNowUptime();
        if (activeCount > 0) {
            for (NSString *key in [_activeTouches allKeys]) {
                if (now - [_activeTouches[key] doubleValue] > kIORecorderActiveTouchStale) {
                    [_activeTouches removeObjectForKey:key];
                }
            }
            activeCount = _activeTouches.count;
            result[@"active_touches"] = @(activeCount);
        }
        if (_idleTimeout > 0.0 && _hasFirstAction && activeCount == 0) {
            double left = _idleTimeout - (now - _lastActivityUptime);
            result[@"idle_remaining_s"] = @(left > 0.0 ? left : 0.0);
        }
    }
    if (_sessionID != nil) {
        NSArray *expanded = ExpandedActionsWithPauses(SortedActionsByTimestamp(_actions), _pauseThreshold);
        result[@"action_count"] = @(expanded.count);
    } else {
        result[@"action_count"] = @0;
    }
    [_lock unlock];
    return [result copy];
}

- (NSDictionary *)exportRecordingWithError:(NSError **)error {
    [_lock lock];
    if (_sessionID == nil) {
        [_lock unlock];
        if (error) {
            *error = MakeCoreError(IORecorderErrorNoSession, @"no recording session available");
        }
        return nil;
    }
    NSArray *sorted = SortedActionsByTimestamp(_actions);
    NSArray *expanded = MaterializeActionsForExport(ExpandedActionsWithPauses(sorted, _pauseThreshold));
    NSDictionary *document = [JSONExporter exportDocumentWithSessionID:_sessionID actions:expanded];
    [_lock unlock];
    return document;
}


static void IORecorderSleepNotificationCallback(CFNotificationCenterRef center, void *observer,
                                                CFStringRef name, const void *object, CFDictionaryRef userInfo) {
    NSString *source = @"unknown";
    if (name != NULL) {
        NSString *raw = (__bridge NSString *)name;
        if ([raw rangeOfString:@"lockcomplete"].location != NSNotFound) {
            source = @"lockcomplete";
        } else if ([raw rangeOfString:@"hasBlankedScreen"].location != NSNotFound) {
            source = @"hasBlankedScreen";
        } else if (raw.length > 0) {
            source = raw;
        }
    }
    [[IORecorderCore sharedCore] handleDeviceSleepWithSource:source];
}

void IORecorderCoreRegisterSleepObservers(void) {
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        CFNotificationCenterRef center = CFNotificationCenterGetDarwinNotifyCenter();
        CFNotificationCenterAddObserver(center, NULL, IORecorderSleepNotificationCallback,
                                        CFSTR("com.apple.springboard.lockcomplete"), NULL,
                                        CFNotificationSuspensionBehaviorDeliverImmediately);
        CFNotificationCenterAddObserver(center, NULL, IORecorderSleepNotificationCallback,
                                        CFSTR("com.apple.springboard.hasBlankedScreen"), NULL,
                                        CFNotificationSuspensionBehaviorDeliverImmediately);
    });
}

@end
