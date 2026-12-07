/**
 * Bilingual Email Templates - Lead Generation Pipeline
 *
 * English + regional language (Hindi, Marathi, Gujarati, Tamil, Telugu, Kannada)
 * for outreach to Indian businesses without websites.
 *
 * Regional copy is written in each language's native script (Devanagari,
 * Gujarati, Tamil, Telugu, Kannada) so recipients read their own language
 * rather than a Roman transliteration. Bodies are base64-encoded by the Gmail
 * sender, so the non-ASCII text is transmitted intact.
 */

export interface BilingualEmailContent {
  subject: string;
  body: string;
}

type Language = "Hindi" | "Marathi" | "Gujarati" | "Tamil" | "Telugu" | "Kannada" | "English";

const TEMPLATES: Record<Language, { greeting: string; body: string; closing: string }> = {
  Hindi: {
    greeting: "नमस्ते,",
    body: "हम आपके व्यवसाय को आगे बढ़ाने में मदद करने के लिए एक पेशेवर वेबसाइट बनाना चाहते हैं।",
    closing: "यदि आप अपना व्यवसाय आगे बढ़ाना चाहते हैं, तो हमसे जुड़ें।",
  },
  Marathi: {
    greeting: "नमस्कार,",
    body: "तुमचा व्यवसाय पुढे नेण्यासाठी मदत करणारी व्यावसायिक वेबसाइट आम्ही तयार करू इच्छितो.",
    closing: "तुम्हाला तुमचा व्यवसाय वाढवायचा असेल तर आमच्याशी संपर्क साधा.",
  },
  Gujarati: {
    greeting: "નમસ્તે,",
    body: "અમે તમારા વ્યવસાયને આગળ વધારવામાં મદદ કરે એવી વ્યાવસાયિક વેબસાઇટ બનાવવા માંગીએ છીએ.",
    closing: "જો તમે તમારો વ્યવસાય આગળ વધારવા માંગતા હો, તો અમારો સંપર્ક કરો.",
  },
  Tamil: {
    greeting: "வணக்கம்,",
    body: "உங்கள் வணிகத்தை மேம்படுத்த உதவும் ஒரு தொழில்முறை வலைத்தளத்தை நாங்கள் உருவாக்க விரும்புகிறோம்.",
    closing: "உங்கள் வணிகத்தை வளர்க்க விரும்பினால் எங்களைத் தொடர்பு கொள்ளுங்கள்.",
  },
  Telugu: {
    greeting: "నమస్కారం,",
    body: "మీ వ్యాపారాన్ని ముందుకు తీసుకెళ్లడంలో సహాయపడే ప్రొఫెషనల్ వెబ్‌సైట్‌ను మేము రూపొందించాలనుకుంటున్నాము.",
    closing: "మీ వ్యాపారాన్ని పెంచుకోవాలనుకుంటే మమ్మల్ని సంప్రదించండి.",
  },
  Kannada: {
    greeting: "ನಮಸ್ಕಾರ,",
    body: "ನಿಮ್ಮ ವ್ಯಾಪಾರವನ್ನು ಮುಂದೆ ಸಾಗಿಸಲು ಸಹಾಯ ಮಾಡುವ ವೃತ್ತಿಪರ ವೆಬ್‌ಸೈಟ್ ಅನ್ನು ನಾವು ರೂಪಿಸಲು ಬಯಸುತ್ತೇವೆ.",
    closing: "ನಿಮ್ಮ ವ್ಯಾಪಾರವನ್ನು ಬೆಳೆಸಲು ಬಯಸಿದರೆ ನಮ್ಮನ್ನು ಸಂಪರ್ಕಿಸಿ.",
  },
  English: {
    greeting: "Hello,",
    body: "We'd love to help you grow your business with a custom website.",
    closing: "We'd love to connect if you'd like to grow your business.",
  },
};

const ENGLISH_BODY = `Hi {businessName},

I'm reaching out from a web development team in India. We specialize in creating custom websites for local businesses like yours.

We've noticed that {businessName} currently has an online presence through directories and social media, but we'd love to help you establish a professional custom website tailored to your practice.

Our custom websites include:
- Professional design matched to your brand identity
- Mobile-responsive layout for all devices
- Easy content management system
- SEO optimization to help potential clients find you online
- Integrated contact forms and appointment scheduling

Would you be interested in seeing a tailored preview of what we could create for {businessName}? We'd love to learn more about your practice and how a custom website could help grow your business.

Best regards,
The Web Development Team

If you don't wish to receive these messages, reply "Stop" or use {optOutLink}.`;

export function generateBilingualEmail(
  businessName: string,
  language: string,
  email?: string,
  optOutBaseUrl?: string
): BilingualEmailContent {
  const template = TEMPLATES[language as Language] || TEMPLATES.English;
  const optOutLink = email && optOutBaseUrl
    ? `${optOutBaseUrl.replace(/\/$/, "")}/api/opt-out?email=${encodeURIComponent(email.toLowerCase())}`
    : "the opt-out link";
  const englishBody = ENGLISH_BODY
    .replace(/{businessName}/g, businessName)
    .replace(/{optOutLink}/g, optOutLink);

  const body = `${englishBody}

---
${template.greeting}

${template.body}

${template.closing}`;

  return {
    subject: `Custom Website for ${businessName} - Free Preview Offer`,
    body,
  };
}

export { TEMPLATES };