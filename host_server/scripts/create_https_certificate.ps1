$ErrorActionPreference = 'Stop'

$certDirectory = Join-Path $env:LOCALAPPDATA 'WaveWatcher\certs'
$appDataDirectory = Join-Path $env:LOCALAPPDATA 'WaveWatcher'
$desktopDirectory = [Environment]::GetFolderPath('Desktop')
$rootCertificatePath = Join-Path $certDirectory 'wavewatcher-root-ca.cer'
$chainPath = Join-Path $certDirectory 'dashboard-chain.pem'
$privateKeyPath = Join-Path $certDirectory 'dashboard-key.pem'
$desktopRootCertificatePath = Join-Path $desktopDirectory 'WaveWatcher-Local-CA.cer'
$rootSubject = 'CN=WaveWatcher Local Root CA'

New-Item -ItemType Directory -Path $certDirectory -Force | Out-Null
Add-Type -AssemblyName System.Security

$certificateGenerator = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;

public static class WaveWatcherCertificateGenerator
{
    public static void Create(
        string certificatePath,
        string keyPath,
        string rootPath,
        string[] ipAddresses,
        string computerName)
    {
        using (RSA rootKey = CreateRsa(3072))
        {
            var rootRequest = new CertificateRequest(
                "CN=WaveWatcher Local Root CA",
                rootKey,
                HashAlgorithmName.SHA256,
                RSASignaturePadding.Pkcs1);
            rootRequest.CertificateExtensions.Add(
                new X509BasicConstraintsExtension(true, false, 0, true));
            rootRequest.CertificateExtensions.Add(
                new X509KeyUsageExtension(
                    X509KeyUsageFlags.KeyCertSign | X509KeyUsageFlags.CrlSign,
                    true));
            rootRequest.CertificateExtensions.Add(
                new X509SubjectKeyIdentifierExtension(rootRequest.PublicKey, false));

            DateTimeOffset now = DateTimeOffset.UtcNow;
            using (X509Certificate2 root = rootRequest.CreateSelfSigned(
                now.AddMinutes(-5),
                now.AddYears(5)))
            using (RSA dashboardKey = CreateRsa(2048))
            {
                var dashboardRequest = new CertificateRequest(
                    "CN=WaveWatcher Dashboard",
                    dashboardKey,
                    HashAlgorithmName.SHA256,
                    RSASignaturePadding.Pkcs1);
                dashboardRequest.CertificateExtensions.Add(
                    new X509BasicConstraintsExtension(false, false, 0, true));
                dashboardRequest.CertificateExtensions.Add(
                    new X509KeyUsageExtension(
                        X509KeyUsageFlags.DigitalSignature |
                        X509KeyUsageFlags.KeyEncipherment,
                        true));

                var enhancedKeyUsage = new OidCollection();
                enhancedKeyUsage.Add(new Oid("1.3.6.1.5.5.7.3.1"));
                dashboardRequest.CertificateExtensions.Add(
                    new X509EnhancedKeyUsageExtension(enhancedKeyUsage, true));

                var subjectNames = new List<byte[]>();
                subjectNames.Add(Tlv(
                    0x82,
                    Encoding.ASCII.GetBytes("localhost")));
                if (!String.IsNullOrWhiteSpace(computerName))
                    subjectNames.Add(Tlv(
                        0x82,
                        Encoding.ASCII.GetBytes(computerName)));
                subjectNames.Add(Tlv(0x87, IPAddress.Loopback.GetAddressBytes()));
                foreach (string value in ipAddresses)
                {
                    IPAddress address;
                    if (IPAddress.TryParse(value, out address) &&
                        address.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork)
                        subjectNames.Add(Tlv(0x87, address.GetAddressBytes()));
                }
                dashboardRequest.CertificateExtensions.Add(
                    new X509Extension(
                        new Oid("2.5.29.17"),
                        Tlv(0x30, Join(subjectNames.ToArray())),
                        false));
                dashboardRequest.CertificateExtensions.Add(
                    new X509SubjectKeyIdentifierExtension(
                        dashboardRequest.PublicKey,
                        false));

                byte[] serial = new byte[16];
                using (RandomNumberGenerator random = RandomNumberGenerator.Create())
                    random.GetBytes(serial);
                serial[0] &= 0x7f;

                using (X509Certificate2 dashboard = dashboardRequest.Create(
                    root,
                    now.AddMinutes(-5),
                    now.AddDays(397),
                    serial))
                {
                    string certificatePem = ToPem("CERTIFICATE", dashboard.RawData);
                    string rootPem = ToPem("CERTIFICATE", root.RawData);
                    File.WriteAllText(
                        certificatePath,
                        certificatePem + rootPem,
                        new UTF8Encoding(false));
                    File.WriteAllText(
                        keyPath,
                        ToPem("PRIVATE KEY", EncodePkcs8(dashboardKey.ExportParameters(true))),
                        new UTF8Encoding(false));
                    File.WriteAllBytes(rootPath, root.RawData);
                }
            }
        }
    }

    private static RSA CreateRsa(int keySize)
    {
        var rsa = new RSACryptoServiceProvider(keySize);
        rsa.PersistKeyInCsp = false;
        return rsa;
    }

    private static string ToPem(string label, byte[] data)
    {
        return "-----BEGIN " + label + "-----\r\n" +
            Convert.ToBase64String(data, Base64FormattingOptions.InsertLineBreaks) +
            "\r\n-----END " + label + "-----\r\n";
    }

    private static byte[] EncodePkcs8(RSAParameters key)
    {
        byte[] rsaPrivateKey = Sequence(
            Integer(new byte[] { 0 }),
            Integer(key.Modulus),
            Integer(key.Exponent),
            Integer(key.D),
            Integer(key.P),
            Integer(key.Q),
            Integer(key.DP),
            Integer(key.DQ),
            Integer(key.InverseQ));

        byte[] rsaEncryptionOid = new byte[] {
            0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86,
            0xf7, 0x0d, 0x01, 0x01, 0x01, 0x05, 0x00
        };
        return Sequence(
            Integer(new byte[] { 0 }),
            rsaEncryptionOid,
            Tlv(0x04, rsaPrivateKey));
    }

    private static byte[] Integer(byte[] value)
    {
        int first = 0;
        while (first < value.Length - 1 && value[first] == 0)
            first++;

        byte[] unsignedValue = new byte[value.Length - first];
        Buffer.BlockCopy(value, first, unsignedValue, 0, unsignedValue.Length);
        if ((unsignedValue[0] & 0x80) != 0)
        {
            byte[] positiveValue = new byte[unsignedValue.Length + 1];
            Buffer.BlockCopy(unsignedValue, 0, positiveValue, 1, unsignedValue.Length);
            unsignedValue = positiveValue;
        }
        return Tlv(0x02, unsignedValue);
    }

    private static byte[] Sequence(params byte[][] values)
    {
        return Tlv(0x30, Join(values));
    }

    private static byte[] Tlv(byte tag, byte[] value)
    {
        using (var output = new MemoryStream())
        {
            output.WriteByte(tag);
            WriteLength(output, value.Length);
            output.Write(value, 0, value.Length);
            return output.ToArray();
        }
    }

    private static void WriteLength(Stream output, int length)
    {
        if (length < 0x80)
        {
            output.WriteByte((byte)length);
            return;
        }

        int count = 0;
        int remaining = length;
        while (remaining > 0)
        {
            count++;
            remaining >>= 8;
        }
        output.WriteByte((byte)(0x80 | count));
        for (int shift = (count - 1) * 8; shift >= 0; shift -= 8)
            output.WriteByte((byte)(length >> shift));
    }

    private static byte[] Join(params byte[][] values)
    {
        int length = 0;
        foreach (byte[] value in values)
            length += value.Length;
        byte[] result = new byte[length];
        int offset = 0;
        foreach (byte[] value in values)
        {
            Buffer.BlockCopy(value, 0, result, offset, value.Length);
            offset += value.Length;
        }
        return result;
    }
}
'@

Add-Type -TypeDefinition $certificateGenerator -Language CSharp

$activeInterfaceIndexes = @(
    Get-NetAdapter -ErrorAction Stop |
        Where-Object { $_.Status -eq 'Up' } |
        Select-Object -ExpandProperty ifIndex
)
$addresses = @(
    Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred |
        Where-Object {
            $_.IPAddress -ne '127.0.0.1' -and
            $_.IPAddress -notlike '169.254.*' -and
            $_.InterfaceIndex -in $activeInterfaceIndexes
        } |
        Select-Object -ExpandProperty IPAddress -Unique
)

[WaveWatcherCertificateGenerator]::Create(
    $chainPath,
    $privateKeyPath,
    $rootCertificatePath,
    $addresses,
    $env:COMPUTERNAME
)

$rootStore = New-Object System.Security.Cryptography.X509Certificates.X509Store(
    [System.Security.Cryptography.X509Certificates.StoreName]::Root,
    [System.Security.Cryptography.X509Certificates.StoreLocation]::CurrentUser
)
$rootCertificate = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2(
    $rootCertificatePath
)
try {
    $rootStore.Open(
        [System.Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite
    )
    $oldCertificates = @(
        $rootStore.Certificates |
            Where-Object { $_.Subject -eq $rootSubject }
    )
    foreach ($oldCertificate in $oldCertificates) {
        $rootStore.Remove($oldCertificate)
    }
    $rootStore.Add($rootCertificate)
} finally {
    $rootStore.Close()
    $rootCertificate.Dispose()
}

Copy-Item -LiteralPath $rootCertificatePath `
    -Destination $desktopRootCertificatePath -Force

Write-Host 'WaveWatcherHub HTTPS certificate created.'
Write-Host 'The local CA is trusted for this Windows user.'
Write-Host "For a tablet, transfer and install this public CA certificate: $desktopRootCertificatePath"
Write-Host 'Keep dashboard-key.pem private; do not copy it to another device.'
Write-Host 'Generated LAN addresses in the certificate:'
$addresses | ForEach-Object { Write-Host "  $_" }
