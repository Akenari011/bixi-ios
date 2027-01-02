/*
 * bixi_sync_streams.inc — Native iOS 26 Back Dual Wide Camera (0.5x / 1x) synchronized streams group
 * for Xiaomi MIX Flip 2 (bixi: OVX8000 wide + S5KJN5 ultra-wide).
 *
 * Pure C + Objective-C runtime + CoreFoundation (included by inject_media.c).
 * Implements an ObjC runtime subclass of BWFigCaptureSynchronizedStreamsGroup so CMCapture exposes
 * AVCaptureDeviceTypeBuiltInDualWideCamera ("Back Dual Wide Camera") with native 0.5x / 1x switching
 * in Apple's stock Camera.app, without touching any undocumented arm64e C-vtable PAC discriminators.
 *
 * Zero proprietary files, zero private symbols hardcoded by address.
 * License: MIT / APSL-2.0
 */

#include <stddef.h>

extern void annibale_camera_set_dual_master(uint32_t sensor);

static IMP original_bixi_capture_device_init;

struct bixi_sync_syms {
	bool        ready;
	CFStringRef port_back;
	CFStringRef port_back_superwide;
	CFStringRef prop_active_streams;
	CFStringRef prop_base_zoom_factors;
	CFStringRef prop_base_zoom_by_port;
	CFStringRef prop_extrinsics;
	CFStringRef prop_master_config;
	CFStringRef prop_master_config_keys;
	CFStringRef prop_max_slave_tm;
	CFStringRef prop_max_slave_fp;
	CFStringRef prop_max_slave_noskip;
	CFStringRef prop_midframe_sync;
	CFStringRef prop_min_master_slave_ratio;
	CFStringRef prop_raw_pool_reqs;
	CFStringRef prop_supported_streams;
	CFStringRef prop_sync_master;
	CFStringRef mk_master;
	CFStringRef mk_slaves_by_port;
	CFStringRef mk_ae_master;
	CFStringRef mk_af_master;
	CFStringRef mk_awb_master;
};

static struct bixi_sync_syms bixi_syms;

static CFStringRef
bixi_sym_cfstr(const char *name)
{
	CFStringRef *p = (CFStringRef *)dlsym(RTLD_DEFAULT, name);
	return (p != NULL && *p != NULL) ? *p : NULL;
}

static void
bixi_sync_init_syms(void)
{
	if (bixi_syms.ready) {
		return;
	}
	bixi_syms.ready = true;
	(void)dlopen("/System/Library/PrivateFrameworks/CMCaptureCore.framework/CMCaptureCore", RTLD_LAZY | RTLD_GLOBAL);
	(void)dlopen("/System/Library/PrivateFrameworks/CMCapture.framework/CMCapture", RTLD_LAZY | RTLD_GLOBAL);

	bixi_syms.port_back = bixi_sym_cfstr("kFigCapturePortType_BackFacingCamera");
	bixi_syms.port_back_superwide = bixi_sym_cfstr("kFigCapturePortType_BackFacingSuperWideCamera");
	bixi_syms.prop_active_streams = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_ActiveStreams");
	bixi_syms.prop_base_zoom_factors = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_BaseZoomFactors");
	bixi_syms.prop_base_zoom_by_port = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_BaseZoomFactorsByPortType");
	bixi_syms.prop_extrinsics = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_Extrinsics");
	bixi_syms.prop_master_config = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MasterConfiguration");
	bixi_syms.prop_master_config_keys = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MasterConfigurationSupportedKeys");
	bixi_syms.prop_max_slave_tm = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MaximumNumberOfEnabledSlaveTimeMachines");
	bixi_syms.prop_max_slave_fp = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MaximumNumberOfSlaveStreamsWithFrameProcessingEnabled");
	bixi_syms.prop_max_slave_noskip = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MaximumNumberOfSlaveStreamsWithoutFrameSkipping");
	bixi_syms.prop_midframe_sync = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MidFrameSynchronizationEnabled");
	bixi_syms.prop_min_master_slave_ratio = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_MinimumMasterToSlaveFrameRateRatio");
	bixi_syms.prop_raw_pool_reqs = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_SensorRawOutputBufferPoolRequirements");
	bixi_syms.prop_supported_streams = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_SupportedStreams");
	bixi_syms.prop_sync_master = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupProperty_SynchronizationMaster");
	bixi_syms.mk_master = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_Master");
	bixi_syms.mk_slaves_by_port = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_SlaveConfigurationByPortType");
	bixi_syms.mk_ae_master = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoExposureControlMaster");
	bixi_syms.mk_af_master = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoFocusControlMaster");
	bixi_syms.mk_awb_master = bixi_sym_cfstr("kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoWhiteBalanceControlMaster");
}

struct bixi_sync_state {
	pthread_mutex_t lock;
	bool            invalidated;
	id              wide_stream;             /* non-owning BWFigCaptureStream (owned by device->_streams) */
	id              ultra_stream;            /* non-owning BWFigCaptureStream (owned by device->_streams) */
	id              sync_master;             /* non-owning BWFigCaptureStream */
	CFArrayRef      streams;                 /* @[wide_stream, ultra_stream] */
	CFArrayRef      active_streams;          /* current active BWFigCaptureStream array */
	CFArrayRef      supported_fig_streams;   /* @[wide.figCaptureStream, ultra.figCaptureStream] */
	CFArrayRef      active_fig_streams;      /* current active figCaptureStream array */
	CFDictionaryRef supported_props;         /* SupportedPropertiesDictionary */
	CFDictionaryRef base_zoom_by_port;       /* { BackSuperWide: 1.0, Back: 2.0 } */
	CFDictionaryRef extrinsics;              /* identity 3x4 (48 B) matrices */
	CFArrayRef      master_config_keys;      /* supported MasterConfiguration keys */
	CFDictionaryRef master_config;           /* latest MasterConfiguration dict */
	CFDictionaryRef raw_pool_reqs;           /* SensorRawOutputBufferPoolRequirements */
	CFNumberRef     num_zero;
	CFNumberRef     num_one;
	uint32_t        last_master_sensor;
};

static Class bixi_sync_group_cls;
static ptrdiff_t bixi_sync_state_offset = -1;

static inline struct bixi_sync_state *
bixi_sync_get_state(id self)
{
	if (self == nil || bixi_sync_state_offset < 0) {
		return NULL;
	}
	return *(struct bixi_sync_state **)((char *)self + bixi_sync_state_offset);
}

static inline void
bixi_sync_set_state(id self, struct bixi_sync_state *st)
{
	if (self != nil && bixi_sync_state_offset >= 0) {
		*(struct bixi_sync_state **)((char *)self + bixi_sync_state_offset) = st;
	}
}

static CFTypeRef
bixi_bw_stream_fig(id bw_stream)
{
	if (bw_stream == nil) {
		return NULL;
	}
	Class cls = object_getClass(bw_stream);
	if (cls != NULL) {
		Ivar iv = class_getInstanceVariable(cls, "_stream");
		if (iv != NULL) {
			return *(CFTypeRef *)((const char *)bw_stream + ivar_getOffset(iv));
		}
	}
	SEL sel = sel_registerName("figCaptureStream");
	if (cls != NULL && class_respondsToSelector(cls, sel)) {
		return ((CFTypeRef (*)(id, SEL))objc_msgSend)(bw_stream, sel);
	}
	return NULL;
}

static CFStringRef
bixi_bw_stream_port(id bw_stream)
{
	if (bw_stream == nil) {
		return NULL;
	}
	return ((CFStringRef (*)(id, SEL))objc_msgSend)(bw_stream, sel_registerName("portType"));
}

static uint32_t
bixi_sensor_for_bw_stream(id bw_stream)
{
	CFStringRef pt = bixi_bw_stream_port(bw_stream);
	if (pt == NULL) {
		return 0u;
	}
	if (bixi_syms.port_back != NULL && CFEqual(pt, bixi_syms.port_back)) {
		return 1u;
	}
	if (bixi_syms.port_back_superwide != NULL && CFEqual(pt, bixi_syms.port_back_superwide)) {
		return 3u;
	}
	return 0u;
}

static uint32_t
bixi_sensor_for_fig_stream(const struct bixi_sync_state *st, CFTypeRef fig)
{
	if (st == NULL || fig == NULL) {
		return 0u;
	}
	if (fig == bixi_bw_stream_fig(st->wide_stream)) {
		return 1u;
	}
	if (fig == bixi_bw_stream_fig(st->ultra_stream)) {
		return 3u;
	}
	return 0u;
}

static CFArrayRef
bixi_make_fig_stream_array(CFArrayRef bw_streams)
{
	if (bw_streams == NULL) {
		return CFArrayCreate(NULL, NULL, 0, &kCFTypeArrayCallBacks);
	}
	CFIndex n = CFArrayGetCount(bw_streams);
	const void *tmp[4];
	CFIndex out_n = 0;
	for (CFIndex i = 0; i < n && out_n < 4; i++) {
		id s = (id)CFArrayGetValueAtIndex(bw_streams, i);
		CFTypeRef fig = bixi_bw_stream_fig(s);
		if (fig != NULL) {
			tmp[out_n++] = fig;
		}
	}
	return CFArrayCreate(NULL, tmp, out_n, &kCFTypeArrayCallBacks);
}

static void
bixi_dict_put_prop(CFMutableDictionaryRef all, CFStringRef key, const char *type_name, const char *access)
{
	if (key == NULL) {
		return;
	}
	CFMutableDictionaryRef entry = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFStringRef t = CFStringCreateWithCString(NULL, type_name, kCFStringEncodingUTF8);
	CFStringRef a = CFStringCreateWithCString(NULL, access, kCFStringEncodingUTF8);
	CFDictionarySetValue(entry, CFSTR("PropertyType"), t);
	CFDictionarySetValue(entry, CFSTR("ReadWriteStatus"), a);
	CFDictionarySetValue(all, key, entry);
	CFRelease(t);
	CFRelease(a);
	CFRelease(entry);
}

static void
bixi_sync_switch_master_sensor(struct bixi_sync_state *st, uint32_t sensor, const char *reason)
{
	if (sensor != 1u && sensor != 3u) {
		return;
	}
	if (st->last_master_sensor != sensor) {
		st->last_master_sensor = sensor;
		say("annibale: syncgroup: master -> %s (sensor=%u, via %s)\n",
		    sensor == 3u ? "BackSuperWide (0.5x)" : "Back (1x)", sensor, reason);
	}
	annibale_camera_set_dual_master(sensor);
}

static struct bixi_sync_state *
bixi_sync_state_create(id wide_stream, id ultra_stream)
{
	struct bixi_sync_state *st = calloc(1, sizeof(*st));
	if (st == NULL) {
		return NULL;
	}
	pthread_mutex_init(&st->lock, NULL);
	st->wide_stream = wide_stream;
	st->ultra_stream = ultra_stream;
	st->sync_master = wide_stream;
	st->last_master_sensor = 1u;

	const void *both[2] = { wide_stream, ultra_stream };
	st->streams = CFArrayCreate(NULL, both, 2, &kCFTypeArrayCallBacks);
	st->active_streams = CFArrayCreateCopy(NULL, st->streams);
	st->supported_fig_streams = bixi_make_fig_stream_array(st->streams);
	st->active_fig_streams = CFArrayCreateCopy(NULL, st->supported_fig_streams);

	/* SupportedPropertiesDictionary */
	CFMutableDictionaryRef sp = CFDictionaryCreateMutable(NULL, 16,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	bixi_dict_put_prop(sp, bixi_syms.prop_active_streams, "Collection", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_base_zoom_factors, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_base_zoom_by_port, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_extrinsics, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_master_config, "Collection", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_master_config_keys, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_max_slave_tm, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_max_slave_fp, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_max_slave_noskip, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_midframe_sync, "Boolean", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_min_master_slave_ratio, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_raw_pool_reqs, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_supported_streams, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_sync_master, "Object", "ReadOnly");
	st->supported_props = sp;

	/* BaseZoomFactorsByPortType: 1.0x for BackSuperWide (0.5x UI), 2.0x for Back (1x UI) */
	CFMutableDictionaryRef bz = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	float z_ultra = 1.0f, z_wide = 2.0f;
	CFNumberRef n_ultra = CFNumberCreate(NULL, kCFNumberFloat32Type, &z_ultra);
	CFNumberRef n_wide = CFNumberCreate(NULL, kCFNumberFloat32Type, &z_wide);
	if (bixi_syms.port_back_superwide != NULL) {
		CFDictionarySetValue(bz, bixi_syms.port_back_superwide, n_ultra);
	}
	if (bixi_syms.port_back != NULL) {
		CFDictionarySetValue(bz, bixi_syms.port_back, n_wide);
	}
	CFRelease(n_ultra);
	CFRelease(n_wide);
	st->base_zoom_by_port = bz;

	/* Extrinsics: 3x4 row-major identity matrix (48 bytes) */
	static const float eye3x4[12] = {
		1.0f, 0.0f, 0.0f, 0.0f,
		0.0f, 1.0f, 0.0f, 0.0f,
		0.0f, 0.0f, 1.0f, 0.0f,
	};
	CFDataRef eye_data = CFDataCreate(NULL, (const UInt8 *)eye3x4, sizeof(eye3x4));
	CFMutableDictionaryRef ext = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	if (bixi_syms.port_back != NULL && bixi_syms.port_back_superwide != NULL) {
		CFMutableDictionaryRef sub_w = CFDictionaryCreateMutable(NULL, 1,
		    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
		CFMutableDictionaryRef sub_u = CFDictionaryCreateMutable(NULL, 1,
		    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
		CFDictionarySetValue(sub_w, bixi_syms.port_back_superwide, eye_data);
		CFDictionarySetValue(sub_u, bixi_syms.port_back, eye_data);
		CFDictionarySetValue(ext, bixi_syms.port_back, sub_w);
		CFDictionarySetValue(ext, bixi_syms.port_back_superwide, sub_u);
		CFRelease(sub_w);
		CFRelease(sub_u);
	}
	CFRelease(eye_data);
	st->extrinsics = ext;

	/* MasterConfigurationSupportedKeys */
	const void *mkeys[5];
	CFIndex mkn = 0;
	if (bixi_syms.mk_master != NULL) mkeys[mkn++] = bixi_syms.mk_master;
	if (bixi_syms.mk_slaves_by_port != NULL) mkeys[mkn++] = bixi_syms.mk_slaves_by_port;
	if (bixi_syms.mk_ae_master != NULL) mkeys[mkn++] = bixi_syms.mk_ae_master;
	if (bixi_syms.mk_af_master != NULL) mkeys[mkn++] = bixi_syms.mk_af_master;
	if (bixi_syms.mk_awb_master != NULL) mkeys[mkn++] = bixi_syms.mk_awb_master;
	st->master_config_keys = CFArrayCreate(NULL, mkeys, mkn, &kCFTypeArrayCallBacks);

	st->master_config = CFDictionaryCreate(NULL, NULL, NULL, 0,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);

	/* SensorRawOutputBufferPoolRequirements */
	CFMutableDictionaryRef rp = CFDictionaryCreateMutable(NULL, 6,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	int32_t v_cnt = 4, v_w = 4096, v_h = 3072, v_al = 64, v_pf = 0x42475241;
	CFNumberRef nc = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_cnt);
	CFNumberRef nw = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_w);
	CFNumberRef nh = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_h);
	CFNumberRef na = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_al);
	CFNumberRef np = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_pf);
	CFDictionarySetValue(rp, CFSTR("MinimumBufferCount"), nc);
	CFDictionarySetValue(rp, CFSTR("Width"), nw);
	CFDictionarySetValue(rp, CFSTR("Height"), nh);
	CFDictionarySetValue(rp, CFSTR("BytesPerRowAlignment"), na);
	CFDictionarySetValue(rp, CFSTR("PlaneAlignment"), na);
	CFDictionarySetValue(rp, CFSTR("PixelFormatType"), np);
	CFRelease(nc);
	CFRelease(nw);
	CFRelease(nh);
	CFRelease(na);
	CFRelease(np);
	st->raw_pool_reqs = rp;

	int32_t zero = 0, one = 1;
	st->num_zero = CFNumberCreate(NULL, kCFNumberSInt32Type, &zero);
	st->num_one = CFNumberCreate(NULL, kCFNumberSInt32Type, &one);
	return st;
}

static void
bixi_sync_dealloc(id self, SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st != NULL) {
		bixi_sync_set_state(self, NULL);
		if (st->streams) CFRelease(st->streams);
		if (st->active_streams) CFRelease(st->active_streams);
		if (st->supported_fig_streams) CFRelease(st->supported_fig_streams);
		if (st->active_fig_streams) CFRelease(st->active_fig_streams);
		if (st->supported_props) CFRelease(st->supported_props);
		if (st->base_zoom_by_port) CFRelease(st->base_zoom_by_port);
		if (st->extrinsics) CFRelease(st->extrinsics);
		if (st->master_config_keys) CFRelease(st->master_config_keys);
		if (st->master_config) CFRelease(st->master_config);
		if (st->raw_pool_reqs) CFRelease(st->raw_pool_reqs);
		if (st->num_zero) CFRelease(st->num_zero);
		if (st->num_one) CFRelease(st->num_one);
		pthread_mutex_destroy(&st->lock);
		free(st);
	}
	struct objc_super sup = { self, class_getSuperclass(bixi_sync_group_cls) };
	((void (*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, sel);
}

static id
bixi_sync_streams(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? (id)st->streams : nil;
}

static id
bixi_sync_active_streams(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) return nil;
	pthread_mutex_lock(&st->lock);
	id res = (id)st->active_streams;
	pthread_mutex_unlock(&st->lock);
	return res;
}

static id
bixi_sync_master(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? st->sync_master : nil;
}

static void
bixi_sync_set_master_prop(id self, __unused SEL sel, id master)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || master == nil) return;
	pthread_mutex_lock(&st->lock);
	st->sync_master = master;
	uint32_t s = bixi_sensor_for_bw_stream(master);
	pthread_mutex_unlock(&st->lock);
	if (s != 0u) {
		bixi_sync_switch_master_sensor(st, s, "setSynchronizationMaster");
	}
}

static BOOL
bixi_sync_master_configurable(__unused id self, __unused SEL sel)
{
	return YES;
}

static BOOL
bixi_sync_stop_supported(__unused id self, __unused SEL sel)
{
	return NO;
}

static int
bixi_sync_stop(__unused id self, __unused SEL sel)
{
	return 0;
}

static void
bixi_sync_invalidate(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st != NULL) {
		pthread_mutex_lock(&st->lock);
		st->invalidated = true;
		pthread_mutex_unlock(&st->lock);
	}
}

static void *
bixi_sync_fig_obj(__unused id self, __unused SEL sel)
{
	return NULL;
}

static id
bixi_sync_supported_props(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? (id)st->supported_props : nil;
}

static CFTypeRef
bixi_sync_lookup_prop(struct bixi_sync_state *st, CFStringRef key, int *err)
{
	if (err != NULL) *err = 0;
	if (st == NULL || key == NULL) {
		if (err != NULL) *err = -12780;
		return NULL;
	}
	if (CFEqual(key, CFSTR("SupportedPropertiesDictionary"))) {
		return st->supported_props;
	}
	if (bixi_syms.prop_active_streams != NULL && CFEqual(key, bixi_syms.prop_active_streams)) {
		return st->active_fig_streams;
	}
	if (bixi_syms.prop_supported_streams != NULL && CFEqual(key, bixi_syms.prop_supported_streams)) {
		return st->supported_fig_streams;
	}
	if (bixi_syms.prop_sync_master != NULL && CFEqual(key, bixi_syms.prop_sync_master)) {
		return bixi_bw_stream_fig(st->sync_master);
	}
	if ((bixi_syms.prop_base_zoom_by_port != NULL && CFEqual(key, bixi_syms.prop_base_zoom_by_port)) ||
	    (bixi_syms.prop_base_zoom_factors != NULL && CFEqual(key, bixi_syms.prop_base_zoom_factors))) {
		return st->base_zoom_by_port;
	}
	if (bixi_syms.prop_extrinsics != NULL && CFEqual(key, bixi_syms.prop_extrinsics)) {
		return st->extrinsics;
	}
	if (bixi_syms.prop_master_config_keys != NULL && CFEqual(key, bixi_syms.prop_master_config_keys)) {
		return st->master_config_keys;
	}
	if (bixi_syms.prop_master_config != NULL && CFEqual(key, bixi_syms.prop_master_config)) {
		return st->master_config;
	}
	if (bixi_syms.prop_min_master_slave_ratio != NULL && CFEqual(key, bixi_syms.prop_min_master_slave_ratio)) {
		return st->num_one;
	}
	if ((bixi_syms.prop_max_slave_tm != NULL && CFEqual(key, bixi_syms.prop_max_slave_tm)) ||
	    (bixi_syms.prop_max_slave_fp != NULL && CFEqual(key, bixi_syms.prop_max_slave_fp)) ||
	    (bixi_syms.prop_max_slave_noskip != NULL && CFEqual(key, bixi_syms.prop_max_slave_noskip))) {
		return st->num_zero;
	}
	if (bixi_syms.prop_midframe_sync != NULL && CFEqual(key, bixi_syms.prop_midframe_sync)) {
		return kCFBooleanFalse;
	}
	if (bixi_syms.prop_raw_pool_reqs != NULL && CFEqual(key, bixi_syms.prop_raw_pool_reqs)) {
		return st->raw_pool_reqs;
	}
	if (err != NULL) *err = -12783;
	return NULL;
}

static id
bixi_sync_copy_property(id self, __unused SEL sel, CFStringRef key, int *err)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) {
		if (err != NULL) *err = -12783;
		return nil;
	}
	pthread_mutex_lock(&st->lock);
	CFTypeRef v = bixi_sync_lookup_prop(st, key, err);
	if (v != NULL) {
		CFRetain(v);
	}
	pthread_mutex_unlock(&st->lock);
	return (id)v;
}

static id
bixi_sync_get_property(id self, __unused SEL sel, CFStringRef key, int *err)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) {
		if (err != NULL) *err = -12783;
		return nil;
	}
	pthread_mutex_lock(&st->lock);
	CFTypeRef v = bixi_sync_lookup_prop(st, key, err);
	pthread_mutex_unlock(&st->lock);
	return (id)v;
}

static int
bixi_sync_set_property(id self, __unused SEL sel, CFStringRef key, id val)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || key == NULL) {
		return 0;
	}
	uint32_t new_sensor = 0u;
	pthread_mutex_lock(&st->lock);
	if (bixi_syms.prop_master_config != NULL && CFEqual(key, bixi_syms.prop_master_config) &&
	    val != nil && CFGetTypeID((CFTypeRef)val) == CFDictionaryGetTypeID()) {
		if (st->master_config != NULL) CFRelease(st->master_config);
		st->master_config = CFDictionaryCreateCopy(NULL, (CFDictionaryRef)val);
		if (bixi_syms.mk_master != NULL) {
			CFTypeRef mfig = CFDictionaryGetValue((CFDictionaryRef)val, bixi_syms.mk_master);
			new_sensor = bixi_sensor_for_fig_stream(st, mfig);
		}
	} else if (bixi_syms.prop_active_streams != NULL && CFEqual(key, bixi_syms.prop_active_streams) &&
	    val != nil && CFGetTypeID((CFTypeRef)val) == CFArrayGetTypeID()) {
		if (st->active_fig_streams != NULL) CFRelease(st->active_fig_streams);
		st->active_fig_streams = CFArrayCreateCopy(NULL, (CFArrayRef)val);
		if (CFArrayGetCount((CFArrayRef)val) == 1) {
			new_sensor = bixi_sensor_for_fig_stream(st, CFArrayGetValueAtIndex((CFArrayRef)val, 0));
		}
	}
	pthread_mutex_unlock(&st->lock);
	if (new_sensor != 0u) {
		bixi_sync_switch_master_sensor(st, new_sensor, "setProperty");
	}
	return 0;
}

static int
bixi_sync_set_active_streams(id self, __unused SEL sel, id streams_arr)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) {
		return 0;
	}
	uint32_t only_sensor = 0u;
	pthread_mutex_lock(&st->lock);
	if (streams_arr != nil && CFGetTypeID((CFTypeRef)streams_arr) == CFArrayGetTypeID()) {
		if (st->active_streams != NULL) CFRelease(st->active_streams);
		st->active_streams = CFArrayCreateCopy(NULL, (CFArrayRef)streams_arr);
		if (st->active_fig_streams != NULL) CFRelease(st->active_fig_streams);
		st->active_fig_streams = bixi_make_fig_stream_array(st->active_streams);
		if (CFArrayGetCount(st->active_streams) == 1) {
			only_sensor = bixi_sensor_for_bw_stream((id)CFArrayGetValueAtIndex(st->active_streams, 0));
		}
	}
	pthread_mutex_unlock(&st->lock);
	if (only_sensor != 0u) {
		bixi_sync_switch_master_sensor(st, only_sensor, "setActiveStreams");
	}
	return 0;
}

static int
bixi_sync_set_master_stream(id self, __unused SEL sel, id master, __unused id slaves)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || master == nil) {
		return 0;
	}
	uint32_t s = bixi_sensor_for_bw_stream(master);
	if (s != 0u) {
		bixi_sync_switch_master_sensor(st, s, "setMasterStream");
	}
	return 0;
}

static int
bixi_sync_set_controls_master(__unused id self, __unused SEL sel, __unused id master)
{
	return 0;
}

static Class
bixi_sync_ensure_class(void)
{
	if (bixi_sync_group_cls != NULL) {
		return bixi_sync_group_cls;
	}
	Class base = objc_getClass("BWFigCaptureSynchronizedStreamsGroup");
	if (base == NULL) {
		return NULL;
	}
	Class cls = objc_allocateClassPair(base, "AnnibaleSyncStreamsGroup", 0);
	if (cls == NULL) {
		bixi_sync_group_cls = objc_getClass("AnnibaleSyncStreamsGroup");
		if (bixi_sync_group_cls != NULL) {
			Ivar iv = class_getInstanceVariable(bixi_sync_group_cls, "_bixiState");
			if (iv != NULL) bixi_sync_state_offset = ivar_getOffset(iv);
		}
		return bixi_sync_group_cls;
	}
	class_addIvar(cls, "_bixiState", sizeof(void *), (uint8_t)__builtin_ctz((unsigned)sizeof(void *)), "^v");
	static const struct method_spec methods[] = {
		{ "dealloc", "v@:", (IMP)bixi_sync_dealloc },
		{ "streams", "@@:", (IMP)bixi_sync_streams },
		{ "activeStreams", "@@:", (IMP)bixi_sync_active_streams },
		{ "synchronizationMaster", "@@:", (IMP)bixi_sync_master },
		{ "setSynchronizationMaster:", "v@:@", (IMP)bixi_sync_set_master_prop },
		{ "synchronizationMasterIsConfigurable", "B@:", (IMP)bixi_sync_master_configurable },
		{ "stopSupported", "B@:", (IMP)bixi_sync_stop_supported },
		{ "stop", "i@:", (IMP)bixi_sync_stop },
		{ "invalidate", "v@:", (IMP)bixi_sync_invalidate },
		{ "figCaptureSynchronizedStreamsGroup", "^v@:", (IMP)bixi_sync_fig_obj },
		{ "supportedProperties", "@@:", (IMP)bixi_sync_supported_props },
		{ "copyProperty:error:", "@@:@^i", (IMP)bixi_sync_copy_property },
		{ "getProperty:error:", "@@:@^i", (IMP)bixi_sync_get_property },
		{ "setProperty:value:", "i@:@@", (IMP)bixi_sync_set_property },
		{ "setActiveStreams:", "i@:@", (IMP)bixi_sync_set_active_streams },
		{ "setMasterStream:slaveConfigurationsByPortType:", "i@:@@", (IMP)bixi_sync_set_master_stream },
		{ "setCameraControlsMasterStream:", "i@:@", (IMP)bixi_sync_set_controls_master },
	};
	for (size_t i = 0; i < sizeof(methods) / sizeof(methods[0]); i++) {
		class_addMethod(cls, sel_registerName(methods[i].selector), methods[i].imp, methods[i].types);
	}
	objc_registerClassPair(cls);
	Ivar iv = class_getInstanceVariable(cls, "_bixiState");
	if (iv != NULL) {
		bixi_sync_state_offset = ivar_getOffset(iv);
	}
	bixi_sync_group_cls = cls;
	return cls;
}

/* -[BWFigCaptureDevice initWithFigCaptureDevice:deviceID:] hook */
static id
bixi_capture_device_init(id self, SEL selector, void *fig_device, id device_id)
{
	id obj = ((id (*)(id, SEL, void *, id))original_bixi_capture_device_init)(self, selector, fig_device, device_id);
	if (obj == nil) {
		return nil;
	}
	bixi_sync_init_syms();
	if (bixi_syms.port_back == NULL || bixi_syms.port_back_superwide == NULL) {
		return obj;
	}
	CFArrayRef streams = ((CFArrayRef (*)(id, SEL))objc_msgSend)(obj, sel_registerName("streams"));
	if (streams == NULL) {
		return obj;
	}
	id wide_stream = nil, ultra_stream = nil;
	CFIndex n = CFArrayGetCount(streams);
	for (CFIndex i = 0; i < n; i++) {
		id s = (id)CFArrayGetValueAtIndex(streams, i);
		CFStringRef pt = bixi_bw_stream_port(s);
		if (pt == NULL) continue;
		if (CFEqual(pt, bixi_syms.port_back)) {
			wide_stream = s;
		} else if (CFEqual(pt, bixi_syms.port_back_superwide)) {
			ultra_stream = s;
		}
	}
	if (wide_stream == nil || ultra_stream == nil) {
		return obj;
	}
	Ivar iv = class_getInstanceVariable(object_getClass(obj), "_synchronizedStreamsGroups");
	if (iv == NULL) {
		say("annibale: media: BWFigCaptureDevice has no _synchronizedStreamsGroups ivar; skipping Dual Wide\n");
		return obj;
	}
	CFArrayRef cur = (CFArrayRef)object_getIvar(obj, iv);
	if (cur != NULL && CFArrayGetCount(cur) > 0) {
		return obj;
	}
	Class grp_cls = bixi_sync_ensure_class();
	if (grp_cls == NULL || bixi_sync_state_offset < 0) {
		return obj;
	}
	id grp = class_createInstance(grp_cls, 0);
	if (grp == nil) {
		return obj;
	}
	struct bixi_sync_state *st = bixi_sync_state_create(wide_stream, ultra_stream);
	if (st == NULL) {
		CFRelease((CFTypeRef)grp);
		return obj;
	}
	bixi_sync_set_state(grp, st);
	const void *one_grp[1] = { grp };
	CFArrayRef arr = CFArrayCreate(NULL, one_grp, 1, &kCFTypeArrayCallBacks);
	CFRelease((CFTypeRef)grp); /* owned by arr */
	if (cur != NULL) {
		CFRelease(cur);
	}
	object_setIvar(obj, iv, (id)arr);
	say("annibale: media: attached AnnibaleSyncStreamsGroup (Back + BackSuperWide) for native 0.5x/1x Dual Wide Camera\n");
	return obj;
}
