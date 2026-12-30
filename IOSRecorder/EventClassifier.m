#import "EventClassifier.h"

NSString * const IORecorderActionClick = @"click";
NSString * const IORecorderActionSwipe = @"swipe";
NSString * const IORecorderActionLongPress = @"long_press";

// Normalized screen displacement (fraction of the window size) that turns a
// gesture into a swipe regardless of duration.
static const double kSwipeDisplacementThreshold = 0.05;
// A stationary touch held at least this long is a long press.
static const NSTimeInterval kLongPressDurationThreshold = 0.5;

@implementation EventClassifier

+ (NSString *)classifyWithDuration:(NSTimeInterval)duration displacement:(double)displacement {
    if (displacement >= kSwipeDisplacementThreshold) {
        return IORecorderActionSwipe;
    }
    if (duration >= kLongPressDurationThreshold) {
        return IORecorderActionLongPress;
    }
    return IORecorderActionClick;
}

@end
