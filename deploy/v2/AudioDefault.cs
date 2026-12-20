using System;
using System.Runtime.InteropServices;
using System.Text;

namespace DfyAudioDev
{
    [StructLayout(LayoutKind.Sequential)]
    struct PROPERTYKEY { public Guid fmtid; public uint pid; }

    [StructLayout(LayoutKind.Explicit, Size = 24)]
    struct PROPVARIANT
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr ptr;
    }

    [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint c);
        [PreserveSig] int GetAt(uint i, out PROPERTYKEY key);
        [PreserveSig] int GetValue(ref PROPERTYKEY key, [MarshalAs(UnmanagedType.Struct)] out PROPVARIANT pv);
        [PreserveSig] int SetValue(ref PROPERTYKEY key, [MarshalAs(UnmanagedType.Struct)] ref PROPVARIANT pv);
        [PreserveSig] int Commit();
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice
    {
        [PreserveSig] int Activate(ref Guid iid, uint clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object iface);
        [PreserveSig] int OpenPropertyStore(uint access, out IPropertyStore properties);
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
        [PreserveSig] int GetState(out uint state);
    }

    [ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceCollection
    {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int Item(uint index, out IMMDevice device);
    }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator
    {
        [PreserveSig] int EnumAudioEndpoints(int dataFlow, uint stateMask, out IMMDeviceCollection collection);
        [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint);
        [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IMMDevice device);
        [PreserveSig] int RegisterEndpointNotificationCallback(IntPtr client);
        [PreserveSig] int UnregisterEndpointNotificationCallback(IntPtr client);
    }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumeratorComObject { }

    [ComImport, Guid("f8679f50-850a-41cf-9c72-430f290290c8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPolicyConfig
    {
        [PreserveSig] int GetMixFormat([MarshalAs(UnmanagedType.LPWStr)] string name, out IntPtr ppFormat);
        [PreserveSig] int GetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string name, bool bDefault, out IntPtr ppFormat);
        [PreserveSig] int ResetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string name);
        [PreserveSig] int SetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr pEndpointFormat, IntPtr mixFormat);
        [PreserveSig] int GetProcessingPeriod([MarshalAs(UnmanagedType.LPWStr)] string name, bool bDefault, out long def, out long min);
        [PreserveSig] int SetProcessingPeriod([MarshalAs(UnmanagedType.LPWStr)] string name, ref long period);
        [PreserveSig] int GetShareMode([MarshalAs(UnmanagedType.LPWStr)] string name, out IntPtr pMode);
        [PreserveSig] int SetShareMode([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr mode);
        [PreserveSig] int GetPropertyValue([MarshalAs(UnmanagedType.LPWStr)] string name, bool bFxStore, ref PROPERTYKEY key, out PROPVARIANT pv);
        [PreserveSig] int SetPropertyValue([MarshalAs(UnmanagedType.LPWStr)] string name, bool bFxStore, ref PROPERTYKEY key, ref PROPVARIANT pv);
        [PreserveSig] int SetDefaultEndpoint([MarshalAs(UnmanagedType.LPWStr)] string name, int role);
        [PreserveSig] int SetEndpointVisibility([MarshalAs(UnmanagedType.LPWStr)] string name, bool visible);
    }

    [ComImport, Guid("870af99c-171d-4f9e-af0d-e63df40c2bc9")]
    class PolicyConfigClient { }

    class Program
    {
        static readonly PROPERTYKEY PKEY_FriendlyName = new PROPERTYKEY { fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"), pid = 14 };

        [DllImport("ole32.dll")]
        static extern int PropVariantClear(ref PROPVARIANT pv);

        static string NameOf(IMMDevice dev)
        {
            IPropertyStore ps;
            if (dev.OpenPropertyStore(0, out ps) != 0 || ps == null) return "";
            PROPVARIANT pv;
            var key = PKEY_FriendlyName;
            if (ps.GetValue(ref key, out pv) != 0) return "";
            try { return pv.ptr != IntPtr.Zero ? Marshal.PtrToStringUni(pv.ptr) : ""; }
            finally { PropVariantClear(ref pv); }
        }

        static IMMDeviceEnumerator Enum()
        {
            return (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
        }

        static int Flow(string s) { return s.StartsWith("c", StringComparison.OrdinalIgnoreCase) ? 1 : 0; }

        static void List(int flow)
        {
            IMMDeviceCollection col;
            Enum().EnumAudioEndpoints(flow, 1, out col);
            uint n; col.GetCount(out n);
            for (uint i = 0; i < n; i++)
            {
                IMMDevice d; col.Item(i, out d);
                string id; d.GetId(out id);
                Console.WriteLine(NameOf(d) + "\t" + id);
            }
        }

        static string GetDefault(int flow)
        {
            IMMDevice d;
            int hr = Enum().GetDefaultAudioEndpoint(flow, 0, out d);
            if (hr != 0 || d == null) return "";
            string id; d.GetId(out id);
            return NameOf(d) + "\t" + id;
        }

        static int SetDefault(int flow, string match)
        {
            IMMDeviceCollection col;
            Enum().EnumAudioEndpoints(flow, 1, out col);
            uint n; col.GetCount(out n);
            string foundId = null, foundName = null;
            for (uint i = 0; i < n; i++)
            {
                IMMDevice d; col.Item(i, out d);
                string nm = NameOf(d);
                if (nm.IndexOf(match, StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    d.GetId(out foundId); foundName = nm; break;
                }
            }
            if (foundId == null) { Console.Error.WriteLine("not found: " + match); return 2; }
            var pc = (IPolicyConfig)new PolicyConfigClient();
            for (int role = 0; role <= 2; role++)
            {
                int hr = pc.SetDefaultEndpoint(foundId, role);
                if (hr != 0) Console.Error.WriteLine("SetDefaultEndpoint role " + role + " hr=0x" + hr.ToString("X8"));
            }
            Console.WriteLine(foundName);
            return 0;
        }

        static int Main(string[] args)
        {
            if (args.Length < 1) { Console.Error.WriteLine("usage: list|get <render|capture> | set <render|capture> <nameSubstr>"); return 1; }
            string cmd = args[0].ToLowerInvariant();
            if (cmd == "list") { List(Flow(args[1])); return 0; }
            if (cmd == "get") { Console.WriteLine(GetDefault(Flow(args[1]))); return 0; }
            if (cmd == "set" && args.Length >= 3) { return SetDefault(Flow(args[1]), args[2]); }
            return 1;
        }
    }
}