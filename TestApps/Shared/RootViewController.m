#import "RootViewController.h"

#import <QuartzCore/QuartzCore.h>
#import <dispatch/dispatch.h>
#import <fcntl.h>
#import <math.h>
#import <sys/stat.h>
#import <unistd.h>

// Layout constants. tests/phase4_common.py mirrors the same formula so that
// automated checks can verify that exported coordinates fall inside the zone
// the tester was asked to touch.
static CGFloat const kHeaderHeight = 118.0;
static CGFloat const kZoneGap = 10.0;
static CGFloat const kSideMargin = 10.0;
static CGFloat const kFooterHeight = 50.0;
static NSUInteger const kMaxTrailGestures = 12;
static CGFloat const kSwipeDisplacementThreshold = 0.05;
static NSTimeInterval const kLongPressDurationThreshold = 0.5;

static NSString * const kTestNumberDefaultsKey = @"IORecorderTestNumber";
static NSString * const kSharedDataDirectory = @"/var/mobile/Library/IOSRecorder";
static NSString * const kSharedLogFile = @"/var/mobile/Library/IOSRecorder/testapp.log";

typedef NS_ENUM(NSInteger, IORecorderTestZoneIndex) {
    IORecorderTestZoneTap = 0,
    IORecorderTestZoneSwipe = 1,
    IORecorderTestZoneLongPress = 2,
    IORecorderTestZoneNone = -1,
};

// The app writes one line per completed UIKit touch so the Python test suite
// can compare the tweak's exported JSON against real on-device ground truth.
static void IORecorderTestLogAppend(NSString *line) {
    static NSString *logPath = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        NSFileManager *fm = [NSFileManager defaultManager];
        [fm createDirectoryAtPath:kSharedDataDirectory withIntermediateDirectories:YES attributes:nil error:nil];
        int fd = open(kSharedLogFile.fileSystemRepresentation, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd >= 0) {
            close(fd);
            logPath = kSharedLogFile;
        } else {
            NSString *docs = [NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES) firstObject];
            [fm createDirectoryAtPath:docs withIntermediateDirectories:YES attributes:nil error:nil];
            logPath = [docs stringByAppendingPathComponent:@"testapp.log"];
        }
    });
    NSData *data = [[line stringByAppendingString:@"\n"] dataUsingEncoding:NSUTF8StringEncoding];
    if (data.length == 0) {
        return;
    }
    int fd = open(logPath.fileSystemRepresentation, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) {
        return;
    }
    const char *cursor = (const char *)data.bytes;
    size_t remaining = (size_t)data.length;
    while (remaining > 0) {
        ssize_t written = write(fd, cursor, remaining);
        if (written <= 0) {
            break;
        }
        cursor += written;
        remaining -= (size_t)written;
    }
    close(fd);
}

@interface IORecorderTestZoneView : UIView

@property (nonatomic, strong) UILabel *titleLabel;
@property (nonatomic, strong) UILabel *subtitleLabel;

- (instancetype)initWithTitle:(NSString *)title subtitle:(NSString *)subtitle color:(UIColor *)color;

@end

@implementation IORecorderTestZoneView

- (instancetype)initWithTitle:(NSString *)title subtitle:(NSString *)subtitle color:(UIColor *)color {
    self = [super initWithFrame:CGRectZero];
    if (self) {
        self.userInteractionEnabled = NO;
        self.layer.cornerRadius = 16.0;
        self.layer.borderWidth = 2.0;
        self.layer.borderColor = [color colorWithAlphaComponent:0.95].CGColor;
        self.backgroundColor = [color colorWithAlphaComponent:0.20];

        _titleLabel = [[UILabel alloc] initWithFrame:CGRectZero];
        _titleLabel.text = title;
        _titleLabel.font = [UIFont boldSystemFontOfSize:22.0];
        _titleLabel.textColor = [UIColor whiteColor];
        _titleLabel.textAlignment = NSTextAlignmentCenter;
        _titleLabel.userInteractionEnabled = NO;
        [self addSubview:_titleLabel];

        _subtitleLabel = [[UILabel alloc] initWithFrame:CGRectZero];
        _subtitleLabel.text = subtitle;
        _subtitleLabel.font = [UIFont systemFontOfSize:13.0];
        _subtitleLabel.textColor = [[UIColor whiteColor] colorWithAlphaComponent:0.75];
        _subtitleLabel.textAlignment = NSTextAlignmentCenter;
        _subtitleLabel.userInteractionEnabled = NO;
        [self addSubview:_subtitleLabel];
    }
    return self;
}

- (void)layoutSubviews {
    [super layoutSubviews];
    CGFloat width = self.bounds.size.width;
    CGFloat height = self.bounds.size.height;
    CGFloat titleHeight = 30.0;
    CGFloat subtitleHeight = 20.0;
    CGFloat blockHeight = titleHeight + 6.0 + subtitleHeight;
    CGFloat top = (height - blockHeight) / 2.0;
    self.titleLabel.frame = CGRectMake(0.0, top, width, titleHeight);
    self.subtitleLabel.frame = CGRectMake(0.0, top + titleHeight + 6.0, width, subtitleHeight);
}

@end

@interface IORecorderTestRootViewController () {
    NSInteger _testNumber;
    NSInteger _localGestureCount;
    UITouch *_trackedTouch;
    CGPoint _startPoint;
    NSTimeInterval _startTimestamp;
    CGFloat _maxDisplacement;
    NSUInteger _moveCount;
    CGFloat _logSampleDistance;
    NSInteger _startZoneIndex;
    UIBezierPath *_currentPath;
    CAShapeLayer *_currentTrail;
    CAShapeLayer *_currentStartDot;
    NSMutableArray<NSArray<CALayer *> *> *_gestureLayers;
    NSMutableArray<NSValue *> *_logSamples;
    CGPoint _lastLogSample;
}

@property (nonatomic, copy) NSString *bundleID;
@property (nonatomic, copy) NSString *displayName;
@property (nonatomic, strong) UILabel *testNumberLabel;
@property (nonatomic, strong) UILabel *appNameLabel;
@property (nonatomic, strong) UILabel *hintLabel;
@property (nonatomic, strong) UIButton *prevButton;
@property (nonatomic, strong) UIButton *nextButton;
@property (nonatomic, strong) IORecorderTestZoneView *tapZoneView;
@property (nonatomic, strong) IORecorderTestZoneView *swipeZoneView;
@property (nonatomic, strong) IORecorderTestZoneView *longPressZoneView;
@property (nonatomic, strong) UILabel *statusLabel;

@end

@implementation IORecorderTestRootViewController

- (instancetype)init {
    self = [super initWithNibName:nil bundle:nil];
    if (self) {
        _testNumber = 1;
        _localGestureCount = 0;
        _maxDisplacement = 0.0;
        _moveCount = 0;
        _startZoneIndex = IORecorderTestZoneNone;
        _gestureLayers = [NSMutableArray array];
    }
    return self;
}

- (void)viewDidLoad {
    [super viewDidLoad];

    self.view.backgroundColor = [UIColor colorWithWhite:0.07 alpha:1.0];
    self.view.multipleTouchEnabled = YES;
    [UIApplication sharedApplication].idleTimerDisabled = YES;

    NSBundle *bundle = [NSBundle mainBundle];
    self.bundleID = [bundle bundleIdentifier] ?: @"unknown";
    self.displayName = [bundle objectForInfoDictionaryKey:@"CFBundleDisplayName"]
        ?: [bundle objectForInfoDictionaryKey:@"CFBundleName"]
        ?: self.bundleID;

    self.testNumberLabel = [[UILabel alloc] initWithFrame:CGRectZero];
    self.testNumberLabel.font = [UIFont boldSystemFontOfSize:34.0];
    self.testNumberLabel.textColor = [UIColor whiteColor];
    self.testNumberLabel.userInteractionEnabled = NO;
    [self.view addSubview:self.testNumberLabel];

    self.appNameLabel = [[UILabel alloc] initWithFrame:CGRectZero];
    self.appNameLabel.font = [UIFont systemFontOfSize:14.0];
    self.appNameLabel.textColor = [UIColor colorWithWhite:0.72 alpha:1.0];
    self.appNameLabel.text = [NSString stringWithFormat:@"%@ · %@", self.displayName, self.bundleID];
    self.appNameLabel.userInteractionEnabled = NO;
    [self.view addSubview:self.appNameLabel];

    self.hintLabel = [[UILabel alloc] initWithFrame:CGRectZero];
    self.hintLabel.font = [UIFont systemFontOfSize:11.0];
    self.hintLabel.textColor = [UIColor colorWithWhite:0.55 alpha:1.0];
    self.hintLabel.numberOfLines = 0;
    self.hintLabel.text = @"‹ › 切换测试编号；录制开始后请勿点击上方按钮，只操作下方感应区域";
    self.hintLabel.userInteractionEnabled = NO;
    [self.view addSubview:self.hintLabel];

    self.prevButton = [self makeStepButtonWithTitle:@"‹" action:@selector(prevTapped:)];
    self.nextButton = [self makeStepButtonWithTitle:@"›" action:@selector(nextTapped:)];
    [self.view addSubview:self.prevButton];
    [self.view addSubview:self.nextButton];

    self.tapZoneView = [[IORecorderTestZoneView alloc] initWithTitle:@"点击区域 TAP"
                                                            subtitle:@"单击此区域"
                                                               color:[UIColor colorWithRed:0.16 green:0.48 blue:0.96 alpha:1.0]];
    self.swipeZoneView = [[IORecorderTestZoneView alloc] initWithTitle:@"滑动区域 SWIPE"
                                                              subtitle:@"按住并拖动（滑动）"
                                                                 color:[UIColor colorWithRed:0.12 green:0.68 blue:0.38 alpha:1.0]];
    self.longPressZoneView = [[IORecorderTestZoneView alloc] initWithTitle:@"长按区域 LONG PRESS"
                                                                  subtitle:@"静止按住 0.5 秒以上再松手"
                                                                     color:[UIColor colorWithRed:0.96 green:0.58 blue:0.12 alpha:1.0]];
    [self.view addSubview:self.tapZoneView];
    [self.view addSubview:self.swipeZoneView];
    [self.view addSubview:self.longPressZoneView];

    self.statusLabel = [[UILabel alloc] initWithFrame:CGRectZero];
    self.statusLabel.font = [UIFont monospacedDigitSystemFontOfSize:12.0 weight:UIFontWeightRegular];
    self.statusLabel.textColor = [UIColor colorWithWhite:0.78 alpha:1.0];
    self.statusLabel.textAlignment = NSTextAlignmentCenter;
    self.statusLabel.text = @"本地手势: 0";
    self.statusLabel.userInteractionEnabled = NO;
    [self.view addSubview:self.statusLabel];

    NSInteger saved = [[NSUserDefaults standardUserDefaults] integerForKey:kTestNumberDefaultsKey];
    if (saved <= 0) {
        saved = 1;
    }
    [self applyTestNumber:saved];
}

- (UIButton *)makeStepButtonWithTitle:(NSString *)title action:(SEL)action {
    UIButton *button = [UIButton buttonWithType:UIButtonTypeCustom];
    button.backgroundColor = [UIColor colorWithWhite:0.20 alpha:1.0];
    [button setTitle:title forState:UIControlStateNormal];
    [button setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    button.titleLabel.font = [UIFont boldSystemFontOfSize:30.0];
    button.layer.cornerRadius = 12.0;
    [button addTarget:self action:action forControlEvents:UIControlEventTouchUpInside];
    return button;
}

- (void)applyTestNumber:(NSInteger)number {
    if (number < 1) {
        number = 99;
    } else if (number > 99) {
        number = 1;
    }
    _testNumber = number;
    [[NSUserDefaults standardUserDefaults] setInteger:number forKey:kTestNumberDefaultsKey];
    self.testNumberLabel.text = [NSString stringWithFormat:@"TEST #%02ld", (long)number];
}

- (void)prevTapped:(UIButton *)sender {
    [self applyTestNumber:_testNumber - 1];
}

- (void)nextTapped:(UIButton *)sender {
    [self applyTestNumber:_testNumber + 1];
}

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];

    CGRect bounds = self.view.bounds;
    CGFloat width = bounds.size.width;
    CGFloat height = bounds.size.height;
    UIEdgeInsets safe = self.view.safeAreaInsets;

    CGFloat headerTop = safe.top + 6.0;
    self.testNumberLabel.frame = CGRectMake(14.0, headerTop, width - 150.0, 44.0);
    self.appNameLabel.frame = CGRectMake(14.0, headerTop + 42.0, width - 150.0, 18.0);
    self.hintLabel.frame = CGRectMake(14.0, headerTop + 62.0, width - 150.0, 48.0);

    CGFloat buttonSize = 56.0;
    self.nextButton.frame = CGRectMake(width - 14.0 - buttonSize, headerTop + 8.0, buttonSize, buttonSize);
    self.prevButton.frame = CGRectMake(width - 14.0 - buttonSize - 8.0 - buttonSize, headerTop + 8.0, buttonSize, buttonSize);

    CGFloat zonesTop = headerTop + kHeaderHeight + 6.0;
    CGFloat zonesBottom = height - safe.bottom - kFooterHeight;
    CGFloat zonesHeight = zonesBottom - zonesTop;
    CGFloat zoneHeight = (zonesHeight - 2.0 * kZoneGap) / 3.0;
    CGFloat zoneWidth = width - 2.0 * kSideMargin;

    self.tapZoneView.frame = CGRectMake(kSideMargin, zonesTop, zoneWidth, zoneHeight);
    self.swipeZoneView.frame = CGRectMake(kSideMargin, zonesTop + (zoneHeight + kZoneGap), zoneWidth, zoneHeight);
    self.longPressZoneView.frame = CGRectMake(kSideMargin, zonesTop + 2.0 * (zoneHeight + kZoneGap), zoneWidth, zoneHeight);

    self.statusLabel.frame = CGRectMake(10.0, height - safe.bottom - 34.0, width - 20.0, 22.0);

    for (NSArray<CALayer *> *group in _gestureLayers) {
        for (CALayer *layer in group) {
            layer.frame = bounds;
        }
    }
}

- (NSInteger)zoneIndexForPoint:(CGPoint)point {
    if (CGRectContainsPoint(self.tapZoneView.frame, point)) {
        return IORecorderTestZoneTap;
    }
    if (CGRectContainsPoint(self.swipeZoneView.frame, point)) {
        return IORecorderTestZoneSwipe;
    }
    if (CGRectContainsPoint(self.longPressZoneView.frame, point)) {
        return IORecorderTestZoneLongPress;
    }
    return IORecorderTestZoneNone;
}

- (NSString *)zoneNameForIndex:(NSInteger)index {
    switch (index) {
        case IORecorderTestZoneTap:
            return @"tap";
        case IORecorderTestZoneSwipe:
            return @"swipe";
        case IORecorderTestZoneLongPress:
            return @"long_press";
        default:
            return @"none";
    }
}

- (CGPoint)normalizedPointForPoint:(CGPoint)point {
    CGSize size = self.view.bounds.size;
    if (size.width <= 0.0 || size.height <= 0.0) {
        return CGPointZero;
    }
    CGFloat x = point.x / size.width;
    CGFloat y = point.y / size.height;
    if (x < 0.0) x = 0.0;
    if (x > 1.0) x = 1.0;
    if (y < 0.0) y = 0.0;
    if (y > 1.0) y = 1.0;
    return CGPointMake(x, y);
}

- (NSString *)classifyWithDuration:(NSTimeInterval)duration displacement:(CGFloat)displacement {
    if (displacement >= kSwipeDisplacementThreshold) {
        return @"swipe";
    }
    if (duration >= kLongPressDurationThreshold) {
        return @"long_press";
    }
    return @"click";
}

- (CAShapeLayer *)dotLayerAtPoint:(CGPoint)point color:(UIColor *)color {
    CGFloat radius = 7.0;
    CAShapeLayer *dot = [CAShapeLayer layer];
    dot.frame = self.view.bounds;
    dot.path = [UIBezierPath bezierPathWithOvalInRect:CGRectMake(point.x - radius, point.y - radius, radius * 2.0, radius * 2.0)].CGPath;
    dot.fillColor = color.CGColor;
    dot.strokeColor = [[UIColor blackColor] colorWithAlphaComponent:0.6].CGColor;
    dot.lineWidth = 1.0;
    return dot;
}

- (void)updateStatusWithText:(NSString *)text {
    self.statusLabel.text = [NSString stringWithFormat:@"本地手势: %ld · %@", (long)_localGestureCount, text];
}

#pragma mark - Touches

- (void)touchesBegan:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    if (_trackedTouch != nil) {
        return;
    }
    UITouch *touch = [touches anyObject];
    if (touch == nil) {
        return;
    }
    _trackedTouch = touch;
    _startPoint = [touch locationInView:self.view];
    _startTimestamp = touch.timestamp;
    _maxDisplacement = 0.0;
    _moveCount = 0;
    _startZoneIndex = [self zoneIndexForPoint:_startPoint];

    CGPoint startNormalized = [self normalizedPointForPoint:_startPoint];
    _logSamples = [NSMutableArray arrayWithObject:[NSValue valueWithCGPoint:startNormalized]];
    _lastLogSample = startNormalized;
    _logSampleDistance = 0.004;

    _currentPath = [UIBezierPath bezierPath];
    [_currentPath moveToPoint:_startPoint];

    _currentTrail = [CAShapeLayer layer];
    _currentTrail.frame = self.view.bounds;
    _currentTrail.fillColor = [UIColor clearColor].CGColor;
    _currentTrail.strokeColor = [[UIColor whiteColor] colorWithAlphaComponent:0.9].CGColor;
    _currentTrail.lineWidth = 4.0;
    _currentTrail.lineCap = kCALineCapRound;
    _currentTrail.lineJoin = kCALineJoinRound;
    _currentTrail.path = _currentPath.CGPath;
    [self.view.layer addSublayer:_currentTrail];

    _currentStartDot = [self dotLayerAtPoint:_startPoint color:[UIColor whiteColor]];
    [self.view.layer addSublayer:_currentStartDot];

    [self updateStatusWithText:@"触摸中…"];
}

- (void)touchesMoved:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    if (_trackedTouch == nil || ![touches containsObject:_trackedTouch]) {
        return;
    }
    CGPoint point = [_trackedTouch locationInView:self.view];
    [_currentPath addLineToPoint:point];
    _currentTrail.path = _currentPath.CGPath;
    _moveCount += 1;

    CGPoint startN = [self normalizedPointForPoint:_startPoint];
    CGPoint currentN = [self normalizedPointForPoint:point];
    CGFloat displacement = (CGFloat)hypot(currentN.x - startN.x, currentN.y - startN.y);
    if (displacement > _maxDisplacement) {
        _maxDisplacement = displacement;
    }
    // Ground truth for the test suite: keep up to 600 samples; when full,
    // thin by half and double the minimum step so very long gestures still
    // cover their entire duration instead of freezing at 200 points (0.4.5).
    if (_logSamples.count >= 600) {
        NSUInteger count = _logSamples.count;
        NSMutableArray<NSValue *> *thinned = [NSMutableArray arrayWithCapacity:count / 2 + 2];
        for (NSUInteger i = 0; i < count; i += 2) {
            [thinned addObject:_logSamples[i]];
        }
        if ((count - 1) % 2 != 0) {
            [thinned addObject:_logSamples.lastObject];
        }
        _logSamples = thinned;
        _logSampleDistance = (CGFloat)fmin((double)_logSampleDistance * 2.0, 0.05);
        _lastLogSample = [_logSamples.lastObject CGPointValue];
    }
    CGFloat step = (CGFloat)hypot(currentN.x - _lastLogSample.x, currentN.y - _lastLogSample.y);
    if (step >= _logSampleDistance) {
        [_logSamples addObject:[NSValue valueWithCGPoint:currentN]];
        _lastLogSample = currentN;
    }
}

- (void)touchesEnded:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    if (_trackedTouch == nil || ![touches containsObject:_trackedTouch]) {
        return;
    }
    UITouch *touch = _trackedTouch;
    CGPoint endPoint = [touch locationInView:self.view];
    [_currentPath addLineToPoint:endPoint];
    _currentTrail.path = _currentPath.CGPath;

    NSTimeInterval duration = touch.timestamp - _startTimestamp;
    if (duration < 0.0) {
        duration = 0.0;
    }
    CGPoint startN = [self normalizedPointForPoint:_startPoint];
    CGPoint endN = [self normalizedPointForPoint:endPoint];
    CGFloat displacement = (CGFloat)hypot(endN.x - startN.x, endN.y - startN.y);
    if (displacement < _maxDisplacement) {
        displacement = _maxDisplacement;
    }
    NSString *type = [self classifyWithDuration:duration displacement:displacement];
    NSString *zoneName = [self zoneNameForIndex:_startZoneIndex];

    // Same epoch conversion as the tweak: Unix time is derived from the wall
    // clock and the monotonic touch timestamp so both timelines are comparable.
    NSTimeInterval nowEpoch = [[NSDate date] timeIntervalSince1970];
    NSTimeInterval nowUptime = [NSProcessInfo processInfo].systemUptime;
    NSTimeInterval startEpoch = nowEpoch - (nowUptime - _startTimestamp);

    NSMutableString *line = [NSMutableString stringWithFormat:
        @"ts=%.6f|bundle=%@|pid=%d|test=%ld|zone=%@|type=%@|start=%.6f,%.6f|end=%.6f,%.6f|dur=%.4f|disp=%.5f|moves=%lu",
        startEpoch, self.bundleID, getpid(), (long)_testNumber, zoneName, type,
        startN.x, startN.y, endN.x, endN.y, duration, displacement, (unsigned long)_moveCount];
    if ([type isEqualToString:@"swipe"] && _logSamples.count > 0) {
        CGPoint last = [_logSamples.lastObject CGPointValue];
        if (hypot(last.x - endN.x, last.y - endN.y) > 1e-6) {
            [_logSamples addObject:[NSValue valueWithCGPoint:endN]];
        }
        NSMutableArray<NSString *> *tokens = [NSMutableArray arrayWithCapacity:_logSamples.count];
        for (NSValue *value in _logSamples) {
            CGPoint p = [value CGPointValue];
            [tokens addObject:[NSString stringWithFormat:@"%.4f,%.4f", p.x, p.y]];
        }
        [line appendFormat:@"|path=%@", [tokens componentsJoinedByString:@";"]];
    }
    IORecorderTestLogAppend(line);

    _localGestureCount += 1;

    UIColor *color = [UIColor whiteColor];
    if ([type isEqualToString:@"swipe"]) {
        color = [UIColor colorWithRed:0.50 green:0.90 blue:0.60 alpha:1.0];
    } else if ([type isEqualToString:@"long_press"]) {
        color = [UIColor colorWithRed:1.0 green:0.74 blue:0.32 alpha:1.0];
    }
    _currentTrail.strokeColor = [color colorWithAlphaComponent:0.95].CGColor;
    _currentStartDot.fillColor = color.CGColor;
    CAShapeLayer *endDot = [self dotLayerAtPoint:endPoint color:color];
    [self.view.layer addSublayer:endDot];

    [_gestureLayers addObject:@[_currentTrail, _currentStartDot, endDot]];
    while (_gestureLayers.count > kMaxTrailGestures) {
        NSArray<CALayer *> *oldest = _gestureLayers.firstObject;
        for (CALayer *layer in oldest) {
            [layer removeFromSuperlayer];
        }
        [_gestureLayers removeObjectAtIndex:0];
    }

    _currentPath = nil;
    _currentTrail = nil;
    _currentStartDot = nil;
    _logSamples = nil;

    [self updateStatusWithText:[NSString stringWithFormat:@"%@ @ (%.3f, %.3f) dur=%.2fs",
                                type, startN.x, startN.y, duration]];
    _trackedTouch = nil;
    _moveCount = 0;
}

- (void)touchesCancelled:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    if (_trackedTouch == nil || ![touches containsObject:_trackedTouch]) {
        return;
    }
    [_currentTrail removeFromSuperlayer];
    [_currentStartDot removeFromSuperlayer];
    _currentPath = nil;
    _currentTrail = nil;
    _currentStartDot = nil;
    _trackedTouch = nil;
    _moveCount = 0;
    _logSamples = nil;

    NSString *zoneName = [self zoneNameForIndex:_startZoneIndex];
    CGPoint startN = [self normalizedPointForPoint:_startPoint];
    NSString *line = [NSString stringWithFormat:
        @"ts=%.6f|bundle=%@|pid=%d|test=%ld|zone=%@|type=cancel|start=%.6f,%.6f|end=%.6f,%.6f|dur=0.0000|disp=0.00000|moves=0",
        [[NSDate date] timeIntervalSince1970], self.bundleID, getpid(), (long)_testNumber, zoneName, startN.x, startN.y, startN.x, startN.y];
    IORecorderTestLogAppend(line);
    [self updateStatusWithText:@"触摸取消"];
}

@end
