"""테스트용 매니페스트 샘플."""

MASTER_PLAYLIST = """#EXTM3U
#EXT-X-VERSION:4
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud1",NAME="Korean",LANGUAGE="ko",DEFAULT=YES,AUTOSELECT=YES,CHANNELS="2",URI="audio/ko/index.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud1",NAME="English",LANGUAGE="en",DEFAULT=NO,AUTOSELECT=YES,CHANNELS="6",URI="audio/en/index.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,FRAME-RATE=29.970,CODECS="avc1.4d401e,mp4a.40.2",AUDIO="aud1"
v0/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720,FRAME-RATE=29.970,CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aud1"
v1/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5800000,RESOLUTION=1920x1080,FRAME-RATE=59.940,CODECS="avc1.640028,mp4a.40.2",AUDIO="aud1"
v2/index.m3u8
"""

MASTER_NO_AUDIO_GROUP = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=854x480
480/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720
720/index.m3u8
"""

MEDIA_PLAYLIST_VOD = """#EXTM3U
#EXT-X-VERSION:4
#EXT-X-TARGETDURATION:7
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-PLAYLIST-TYPE:VOD
#EXTINF:6.006,
seg0.ts
#EXTINF:6.006,
seg1.ts
#EXTINF:3.003,
sub/seg2.ts
#EXT-X-ENDLIST
"""

MEDIA_PLAYLIST_LIVE = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:1200
#EXTINF:4.000,
live1200.ts
#EXTINF:4.000,
live1201.ts
"""

MEDIA_PLAYLIST_AES128 = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:10
#EXT-X-KEY:METHOD=AES-128,URI="https://cdn.example.com/key.bin",IV=0x0123456789ABCDEF0123456789ABCDEF
#EXTINF:10.0,
enc0.ts
#EXTINF:10.0,
enc1.ts
#EXT-X-ENDLIST
"""

MEDIA_PLAYLIST_FMP4 = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:6
#EXT-X-MAP:URI="init.mp4"
#EXTINF:6.0,
seg0.m4s
#EXTINF:6.0,
seg1.m4s
#EXT-X-ENDLIST
"""

MEDIA_PLAYLIST_DRM = """#EXTM3U
#EXT-X-VERSION:5
#EXT-X-TARGETDURATION:6
#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://abc123",KEYFORMAT="com.apple.streamingkeydelivery",KEYFORMATVERSIONS="1"
#EXTINF:6.0,
drm0.ts
#EXT-X-ENDLIST
"""

MEDIA_PLAYLIST_BYTERANGE = """#EXTM3U
#EXT-X-VERSION:4
#EXT-X-TARGETDURATION:10
#EXTINF:10.0,
#EXT-X-BYTERANGE:75232@0
main.ts
#EXTINF:10.0,
#EXT-X-BYTERANGE:82112@75232
main.ts
#EXT-X-ENDLIST
"""

DASH_MPD = """<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static"
     mediaPresentationDuration="PT0H10M30.5S" minBufferTime="PT1.5S"
     profiles="urn:mpeg:dash:profile:isoff-live:2011">
  <Period id="0">
    <AdaptationSet mimeType="video/mp4" segmentAlignment="true" startWithSAP="1">
      <SegmentTemplate media="video/$RepresentationID$/seg-$Number$.m4s"
                       initialization="video/$RepresentationID$/init.mp4"
                       duration="4000" timescale="1000" startNumber="1"/>
      <Representation id="v360" codecs="avc1.4d401e" width="640" height="360" bandwidth="800000" frameRate="30"/>
      <Representation id="v720" codecs="avc1.4d401f" width="1280" height="720" bandwidth="2400000" frameRate="30"/>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4" lang="ko" segmentAlignment="true">
      <SegmentTemplate media="audio/$RepresentationID$/seg-$Number$.m4s"
                       initialization="audio/$RepresentationID$/init.mp4"
                       duration="4000" timescale="1000" startNumber="1"/>
      <Representation id="a128" codecs="mp4a.40.2" bandwidth="128000" audioSamplingRate="48000"/>
    </AdaptationSet>
  </Period>
</MPD>
"""

DASH_MPD_DRM = """<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT1M">
  <Period>
    <AdaptationSet mimeType="video/mp4">
      <ContentProtection schemeIdUri="urn:uuid:EDEF8BA9-79D6-4ACE-A3C8-27DCD51D21ED" value="Widevine"/>
      <SegmentTemplate media="seg-$Number$.m4s" initialization="init.mp4" duration="4000" timescale="1000"/>
      <Representation id="v1" width="1280" height="720" bandwidth="2400000"/>
    </AdaptationSet>
  </Period>
</MPD>
"""

HTML_WITH_VIDEO_TAG = """<!DOCTYPE html>
<html><head>
<meta property="og:video" content="https://cdn.example.com/og/movie.mp4">
<meta property="og:title" content="샘플 영상 제목">
</head><body>
<video id="player" poster="/poster.jpg">
  <source src="/media/main-1080p.mp4" type="video/mp4">
  <source src="https://cdn.example.com/media/main.webm" type="video/webm">
</video>
</body></html>
"""

HTML_WITH_JS_CONFIG = r"""<!DOCTYPE html>
<html><head><title>강의 03강</title></head><body>
<div id="player"></div>
<script>
  var playerConfig = {
    "autoplay": true,
    "sources": [
      {"file": "https:\/\/stream.example.com\/hls\/lecture03\/master.m3u8", "label": "auto"}
    ],
    "tracks": []
  };
  window.FALLBACK_MPD = "https://stream.example.com/dash/lecture03/manifest.mpd";
</script>
</body></html>
"""

HTML_WITH_IFRAME = """<!DOCTYPE html>
<html><body>
<h1>본문</h1>
<iframe src="/embed/player?id=99" width="640" height="360"></iframe>
<iframe src="https://ads.example.net/banner"></iframe>
</body></html>
"""

HTML_NO_VIDEO = """<!DOCTYPE html>
<html><body><p>영상이 없는 페이지입니다.</p></body></html>
"""

DASH_MPD_TIMELINE = """<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT20S">
  <Period>
    <BaseURL>chunks/</BaseURL>
    <AdaptationSet mimeType="video/mp4">
      <SegmentTemplate media="v-$RepresentationID$-$Time$.m4s"
                       initialization="v-$RepresentationID$-init.mp4" timescale="1000">
        <SegmentTimeline>
          <S t="0" d="4000" r="2"/>
          <S d="8000"/>
        </SegmentTimeline>
      </SegmentTemplate>
      <Representation id="hi" width="1920" height="1080" bandwidth="6000000"/>
    </AdaptationSet>
  </Period>
</MPD>
"""
