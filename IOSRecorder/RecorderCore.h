#import <Foundation/Foundation.h>

extern NSString * const IORecorderErrorDomain;

typedef NS_ENUM(NSInteger, IORecorderErrorCode) {
    IORecorderErrorAlreadyRecording = 1,
    IORecorderErrorNotRecording = 2,
    IORecorderErrorNoSession = 3,
    IORecorderErrorInvalidScope = 4,
    IORecorderErrorInvalidEvents = 5,
    IORecorderErrorInvalidPauseThreshold = 6,
    IORecorderErrorInvalidIdleTimeout = 7,
    IORecorderErrorInvalidMaxDuration = 8,
    IORecorderErrorInvalidMaxActions = 9,
    IORecorderErrorNoClientConnected = 10,
    IORecorderErrorClientNotAuthorized = 11,
};

NSString *IORecorderErrorCodeString(IORecorderErrorCode code);

/// Cross-process recording gate: the host process creates a marker file while a
/// session is active and removes it on stop/respring. Injected apps check this
/// flag before capturing touches.
BOOL IORecorderIsRecordingActive(void);
void IORecorderResetRecordingState(void);

/// Darwin notifications (lock / screen blank) discard an in-progress recording.
void IORecorderCoreRegisterSleepObservers(void);

@interface IORecorderCore : NSObject

+ (instancetype)sharedCore;

/// Starts a session. Options:
///   scope: "all"; events: non-empty subset of click/swipe/long_press;
///   pause_threshold: seconds (default 0);
///   idle_timeout_s: seconds, default 30, 0 disables (counts only after the
///                   first action; active touches keep the session alive);
///   max_duration_s: seconds, default 3600, 0 disables;
///   max_actions: 100..50000, default 50000;
///   client_id: id of the connected control-channel client (required).
- (NSDictionary *)startRecordingWithOptions:(NSDictionary *)options error:(NSError **)error;
- (NSDictionary *)stopRecordingWithError:(NSError **)error;
- (NSDictionary *)status;
- (NSDictionary *)exportRecordingWithError:(NSError **)error;

/// YES while a session is actively recording.
- (BOOL)isRecordingSession;

/// Activity heartbeat from an injected process' TouchCapture: state is
/// "begin" (touch down), "ping" (held/moving, ~1s) or "end" (up/cancel).
- (void)handleActivity:(NSString *)touchID state:(NSString *)state;

/// Clears the current recording (device sleep / control client lost). Stopped
/// sessions kept in memory for export are NOT discarded by this.
/// Logs the number of dropped actions and the session id.
- (void)discardRecordingWithReason:(NSString *)reason;

/// Same as above, with a free-form trigger source (e.g. which sleep
/// notification fired) recorded in the discard log line.
- (void)discardRecordingWithReason:(NSString *)reason source:(NSString *)source;

- (void)handleDeviceSleep;

/// Sleep notification entry point: source is the Darwin notification that
/// fired ("lockcomplete" or "hasBlankedScreen").
- (void)handleDeviceSleepWithSource:(NSString *)source;

/// Accepts one action from an injected app. Returns NO when no session is
/// active, the action type is not enabled for the session, or the payload is
/// invalid / duplicated.
- (BOOL)ingestAction:(NSDictionary *)action;

@end
