ARCHS = arm64
TARGET = iphone:clang:15.6:15.0
THEOS_PACKAGE_SCHEME = rootless

INSTALL_TARGET_PROCESSES = SpringBoard

include $(THEOS)/makefiles/common.mk

TWEAK_NAME = IOSRecorder
IOSRecorder_FILES = Tweak.x \
	IOSRecorder/Logger.m \
	IOSRecorder/DeviceIdentity.m \
	IOSRecorder/RecorderCore.m \
	IOSRecorder/JSONExporter.m \
	IOSRecorder/EventClassifier.m \
	IOSRecorder/TouchCapture.m \
	IOSRecorder/IPCTransport.m \
	IOSRecorder/ControlChannel.m \
	IOSRecorder/ScreenInfo.m \
	IOSRecorder/HTTPServer.m
IOSRecorder_CFLAGS = -fobjc-arc -I$(THEOS_PROJECT_DIR)
IOSRecorder_FRAMEWORKS = Foundation UIKit CoreGraphics

include $(THEOS_MAKE_PATH)/tweak.mk
