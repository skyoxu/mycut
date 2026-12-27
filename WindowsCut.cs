using System;
using System.IO;
using System.Globalization;

using Windows.Storage;
using Windows.Media.Editing;
using Windows.Media.MediaProperties;
using Windows.Media.Transcoding;
using Windows.UI;

class WindowsCut {
    [MTAThread]
    static int Main(string[] args) {
        CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;
        try { Run(args); return 0; }
        catch (Exception e) { Console.Error.WriteLine(e); return 1; }
    }

    static T Wait<T>(Windows.Foundation.IAsyncOperation<T> op) {
        while(op.Status == Windows.Foundation.AsyncStatus.Started) System.Threading.Thread.Sleep(30);
        return op.GetResults();
    }
    static T Wait<T,U>(Windows.Foundation.IAsyncOperationWithProgress<T,U> op) {
        while(op.Status == Windows.Foundation.AsyncStatus.Started) System.Threading.Thread.Sleep(70);
        return op.GetResults();
    }
    static void Run(string[] args) {
        var movie = new MediaComposition();
        var demo = args[0] == "--demo";
        var profile = MediaEncodingProfile.CreateMp4(VideoEncodingQuality.Wvga);
        if (demo) {
            if (args.Length > 2) {
                var wav = Wait(StorageFile.GetFileFromPathAsync(Path.GetFullPath(args[2])));
                movie.BackgroundAudioTracks.Add(Wait(BackgroundAudioTrack.CreateFromFileAsync(wav)));
            }
            foreach (var color in new [] {Colors.SteelBlue,Colors.Salmon,Colors.Teal})
                movie.Clips.Add(MediaClip.CreateFromColor(color,TimeSpan.FromSeconds(2)));
        } else {
            var file = Wait(StorageFile.GetFileFromPathAsync(Path.GetFullPath(args[0])));
            var clip = Wait(MediaClip.CreateFromFileAsync(file));
            if (args.Length == 2 && args[1] == "--tracks") {
                Console.WriteLine(clip.EmbeddedAudioTracks.Count); return;
            }
            if (args.Length == 1) { Console.WriteLine(clip.OriginalDuration.TotalSeconds); return; }
            foreach (var line in File.ReadAllLines(args[2])) {
                var t = line.Split(' ');
                var part = clip.Clone();
                part.TrimTimeFromStart = TimeSpan.FromSeconds(double.Parse(t[0]));
                part.TrimTimeFromEnd = TimeSpan.FromSeconds(Math.Max(0,clip.OriginalDuration.TotalSeconds-double.Parse(t[1])));
                movie.Clips.Add(part);
            }
            var original = movie.CreateDefaultEncodingProfile().Video;
            profile.Video.Width=original.Width;
            profile.Video.Height=original.Height;
            profile.Video.Bitrate=Math.Max(2000000u,original.Bitrate);
            profile.Video.FrameRate.Numerator=original.FrameRate.Numerator;
            profile.Video.FrameRate.Denominator=original.FrameRate.Denominator;
        }
        var path = Path.GetFullPath(args[1]);
        var folder = Wait(StorageFolder.GetFolderFromPathAsync(Path.GetDirectoryName(path)));
        var output = Wait(folder.CreateFileAsync(Path.GetFileName(path),CreationCollisionOption.FailIfExists));
        var status = Wait(movie.RenderToFileAsync(output,MediaTrimmingPreference.Precise,profile));
        if (status != TranscodeFailureReason.None) throw new Exception(status.ToString());
    }
}
