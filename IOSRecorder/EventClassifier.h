#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>

FOUNDATION_EXPORT NSString * const IORecorderActionClick;
FOUNDATION_EXPORT NSString * const IORecorderActionSwipe;
FOUNDATION_EXPORT NSString * const IORecorderActionLongPress;

@interface EventClassifier : NSObject

/// Classifies a completed touch. `displacement` is the normalized Euclidean
/// distance between the touch start and its farthest point.
+ (NSString *)classifyWithDuration:(NSTimeInterval)duration
                      displacement:(double)displacement;

@end
