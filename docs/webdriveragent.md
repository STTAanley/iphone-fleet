# iOS 15 to 26: installing WebDriverAgent

Up to iOS 26, Apple gives no way to touch the screen from a computer without a helper app on the phone. That app is
[WebDriverAgent](https://github.com/appium/WebDriverAgent), the open source one that Appium uses. It has to be signed
with an Apple account and installed once per phone. iPhone Fleet finds it and starts it by itself after that.

iPhones with iOS 27 or newer do not need any of this.

## With a paid Apple Developer account (best for many phones)

One signature works on up to 100 registered iPhones for a year.

1. In the Apple developer portal, register the phones, then create a development certificate (`.p12`) and a
   development provisioning profile (`.mobileprovision`) that includes them.
2. Download [go-ios](https://github.com/danielpaulus/go-ios/releases).
3. For each phone:

   ```
   ios ui install wda --p12file=cert.p12 --p12password=PASSWORD --profile=fleet.mobileprovision --udid=PHONE_UDID
   ```

## With a free Apple ID (good for trying it out)

Apple limits free signatures to 7 days, so you will have to repeat this every week.

1. Download `WebDriverAgentRunner-Runner.zip` from the
   [WebDriverAgent releases](https://github.com/appium/WebDriverAgent/releases). Unpack it, put the `.app` folder in a
   folder named `Payload`, zip `Payload` and rename the archive to `WebDriverAgent.ipa`.
2. Install that file with a sideloading tool such as [Sideloadly](https://sideloadly.io).

## On the phone

1. Settings > General > VPN & Device Management: trust the developer.
2. Settings > Privacy & Security > Developer Mode: turn it on and restart (iOS 16 and newer).
