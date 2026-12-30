#import <Foundation/Foundation.h>

@interface IORecorderHTTPServer : NSObject

+ (instancetype)sharedServer;

- (BOOL)startOnPort:(uint16_t)port error:(NSError **)error;
- (void)stop;

@property (nonatomic, readonly, getter=isRunning) BOOL running;
@property (nonatomic, readonly) uint16_t port;

@end
