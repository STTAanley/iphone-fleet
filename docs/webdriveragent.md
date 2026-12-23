# iOS 15 and 16: the helper app

On iOS 15 and 16 a computer cannot touch the screen without a helper app on the phone. That app is
[WebDriverAgent](https://github.com/appium/WebDriverAgent), the open source one that Appium uses. Without it iPhone Fleet
still shows the picture, opens apps and sets the location. iPhones with iOS 17.4 or newer do not need it; there it only
makes the picture smoother.

Apple runs such an app only when somebody with an Apple account signed it.

## Automatic, with a paid Apple Developer account

This is the way for many phones. The [Apple Developer Program](https://developer.apple.com/programs/) costs 99 USD a year
and covers [up to 100 iPhones](https://developer.apple.com/help/account/devices/devices-overview/).

1. Sign in at [appstoreconnect.apple.com](https://appstoreconnect.apple.com), open *Users and Access > Integrations* and
   create a team key with the *Admin* role. Download its `.p8` file, which Apple allows only once.
2. In iPhone Fleet open *Settings > Phones*, enter the *Issuer ID* and the *Key ID*, choose the file and click
   *Check and save*. Apple is asked at once whether the key is right.

From then on every connected iPhone with iOS 15 or 16 is registered, and the app signed and installed, without you. On
newer phones the button *Smoother picture* in the same place does it.

What happens with your key: it is stored encrypted on this computer and sent only to Apple, by
[go-ios](https://github.com/danielpaulus/go-ios). iPhone Fleet creates one certificate in your account and never revokes
others. The signature lasts a year and is renewed when it runs out.

**State:** the whole way is tested with stand-ins for Apple and the phone, and the tool reaches the real Apple server. It
has not been carried out with a real account yet. It works on Windows; elsewhere follow the steps below.

## By hand, with a free Apple ID

Good for trying it out on up to three phones. Apple ends such signatures after 7 days, so you repeat this every week.

1. Download `WebDriverAgentRunner-Runner.zip` from the
   [WebDriverAgent releases](https://github.com/appium/WebDriverAgent/releases). Unpack it, put the `.app` folder in a
   folder named `Payload`, zip `Payload` and rename the archive to `WebDriverAgent.ipa`.
2. Install that file with a sideloading tool such as [Sideloadly](https://sideloadly.io).
3. On the phone: *Settings > General > VPN & Device Management*, trust the developer.

iPhone Fleet finds the app and starts it by itself.
