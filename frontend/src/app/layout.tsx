import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono, Fraunces } from "next/font/google";
import { Toaster } from "@/components/ui/sonner";
import { Providers } from "@/lib/providers";
import { PwaRegister } from "@/components/pwa-register";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

const fraunces = Fraunces({
  variable: "--font-fraunces",
  subsets: ["latin"],
  axes: ["opsz", "SOFT"],
});

export const metadata: Metadata = {
  title: "LinkForge - URL Shortener",
  description: "Create short links, track performance, and manage them with your team.",
  applicationName: "LinkForge",
  manifest: "/manifest.webmanifest",
  icons: {
    icon: "/favicon.svg",
    apple: "/icon-192.png",
  },
  appleWebApp: {
    capable: true,
    title: "LinkForge",
    statusBarStyle: "default",
  },
  other: {
    "google-site-verification": "eo9WMAMMMPONVPpj-LwY_9rVJ-tE4ZfbKQmAk0xw0Mc",
  },
  openGraph: {
    title: "LinkForge - URL Shortener",
    description: "Create short links, track performance, and manage them with your team.",
    url: "https://url-shortner-peay.vercel.app",
    siteName: "LinkForge",
    type: "website",
  },
  twitter: {
    card: "summary_large_image",
    title: "LinkForge - URL Shortener",
    description: "Create short links, track performance, and manage them with your team.",
  },
  metadataBase: new URL("https://url-shortner-peay.vercel.app"),
};

export const viewport: Viewport = {
  themeColor: "#059669",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${geistSans.variable} ${geistMono.variable} ${fraunces.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col">
        <Providers>
          {children}
          <Toaster />
          <PwaRegister />
        </Providers>
      </body>
    </html>
  );
}
