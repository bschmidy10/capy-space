// MyRecall Command Palette extension. Based on Microsoft's TemplateCmdPalExtension (MIT license).
using System;
using System.Threading;
using Microsoft.CommandPalette.Extensions;
using Shmuelie.WinRTServer;
using Shmuelie.WinRTServer.CsWinRT;

namespace MyRecallCmdPal;

public class Program
{
    [MTAThread]
    public static void Main(string[] args)
    {
        if (args.Length > 0 && args[0] == "-RegisterProcessAsComServer")
        {
            global::Shmuelie.WinRTServer.ComServer server = new();
            ManualResetEvent disposed = new(false);
            MyRecallExtension instance = new(disposed);
            server.RegisterClass<MyRecallExtension, IExtension>(() => instance);
            server.Start();
            disposed.WaitOne();
            server.Stop();
            server.UnsafeDispose();
        }
        else
        {
            Console.WriteLine("This is the Capy Space Command Palette extension; Command Palette starts it.");
        }
    }
}
